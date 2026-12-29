# Gateway API Contract (V1)

**Status: APPROVED by the developer on 2026-12-29, including every [PROPOSED] default below.** Written before the code, like the
[identity contract](api_contract_identity.md). Once approved, a change is
explained, approved, and made here first.

Items tagged **[DECIDED]** were chosen by the developer. Items tagged
**[PROPOSED]** were suggested defaults, now approved as written. Items tagged **[VERIFY]**
must be checked against OpenWeather's official documentation before use.

## Conventions

- Base path `/api/v1`. JSON responses (UTF-8). Same error shape as the
  identity contract: `{ "error": { "code": "...", "message": "..." } }`.
- Credential: the tenant's **API key** in the `X-API-Key` header **[PROPOSED]**.
  It is never accepted as a bearer token, and access tokens are never accepted here.
- The OpenWeather credential lives only on the server. It never appears in any
  response, error, header or log.
- No stack traces, upstream error bodies, SQL, or internal identifiers in any error.

## Endpoint

| Method | Path | Auth | Success |
|---|---|---|---|
| GET | `/api/v1/weather` | `X-API-Key` | `200` |

### GET /api/v1/weather

Query parameters:

| Name | Required | Rule |
|---|---|---|
| `lat` | yes | number, -90 to 90 |
| `lon` | yes | number, -180 to 180 |
| `units` | no | `standard`, `metric` or `imperial`; default `metric` **[PROPOSED]** |

**[DECIDED]** Coordinates only. City-name, city-ID and ZIP lookups are not
offered (OpenWeather marks them deprecated and recommends coordinates).
Unknown query parameters are ignored and never forwarded upstream.

Normalization **[PROPOSED]**: `lat` and `lon` are rounded to 2 decimals
(about 1 km) before the cache lookup **and** before the upstream call, so a
cached answer always matches the parameters that produced it.

Success `200`: the current-weather JSON from OpenWeather, passed through
unchanged (one provider, no abstraction layer in V1).
Response header `X-Cache: HIT` or `MISS` **[PROPOSED]**.

## Errors

| Status | Code | When | `usage_logs` row | Billable |
|---|---|---|---|---|
| 401 | `invalid_api_key` | header missing, malformed, unknown or revoked key | no | n/a |
| 403 | `account_disabled` | valid key, tenant deactivated | no | n/a |
| 422 | `validation_error` | bad or missing `lat`/`lon`/`units` (with `details`, never echoing input) | no **[PROPOSED]** | n/a |
| 429 | `rate_limit_exceeded` | plan quota used up | no | n/a |
| 503 | `service_unavailable` | Redis unreachable (see Redis failure) | no | n/a |
| 502 | `upstream_error` | OpenWeather returned 5xx, 401, 429, 404, or an unreadable body | yes | **no** |
| 504 | `upstream_timeout` | OpenWeather did not answer in time | yes | **no** |
| 200 | | fresh or cached answer | yes | **yes** |

**[DECIDED] Billing:** only a `200` is billable. A cache hit is billed like a
miss (the tenant received a weather answer). Failures are logged
(`billable=false`) but free.

Upstream 401 and 429 mean *our* shared OpenWeather key is misconfigured or
exhausted, which is not the tenant's problem and not something to expose. They
are returned as a generic `502 upstream_error`, and logged and counted as a
metric so the operator notices.

### 429 shape **[PROPOSED]**

```json
{ "error": { "code": "rate_limit_exceeded", "message": "Daily request limit reached" } }
```

with header `Retry-After: <seconds>` (approximate, at least 1). A 429 does
not consume quota and is not logged as usage.

### Rate limiting **[DECIDED in design]**

Per tenant, `plans.requests_per_day` over a rolling 24 hours, one atomic
Redis script. Every request that passes authentication and validation takes a
quota slot, including ones that later fail upstream **[PROPOSED]** (refunding
would add a second atomic step for little value in V1).

### Redis failure **[DECIDED]**

Rate limiter **fails closed**: if Redis cannot be reached, the gateway returns
`503 service_unavailable` (with `Retry-After`) and does not call OpenWeather.
Quotas cannot be bypassed and the shared upstream key is protected. In V1 any
Redis error on this path (limiter or cache) is a `503`; there is no partial fallback.

## Caching

- Key: the normalized `lat`, `lon`, `units` only. **Never the tenant.**
- Only successful (`200`) upstream responses are cached.
- TTL: **600 seconds** **[PROPOSED]**. OpenWeather states its data updates no
  more often than every 10 minutes and recommends at most one call per location
  per 10 minutes, so a 10-minute TTL loses nothing.
- Stampede protection is not built in V1 (taught, not solved).

## Upstream call **[PROPOSED]**

- Single request to OpenWeather's current-weather endpoint with `lat`, `lon`,
  `units`, and the server-side key. No retries in V1.
- Timeouts: 2 s to connect, 5 s total.
- Only a `200` with a JSON object body is accepted; anything else is `502`.

## Usage recording

After the response, a `usage_logs` row is written via `BackgroundTasks` for
the rows marked "yes" above: `endpoint` = `/api/v1/weather`, `cache_hit`,
`upstream_status` (NULL on a cache hit), `response_status`, `latency_ms`,
`billable`. A request that fails before quota is taken writes nothing.

## Configuration this adds

- `OPENWEATHER_API_KEY`: no default; startup fails if missing. Placeholder in
  `.env.example` only. **The developer supplies the real value in `.env`.**
- `REDIS_URL`, cache TTL, upstream timeouts.

## Not verified yet **[VERIFY]**

- Free-plan call limits (per minute and per month) from the official pricing page.
- Whether `cod` in OpenWeather responses is a number or a string (we pass the body through, so it only matters for tests).
- A new OpenWeather key can take up to two hours to activate (official FAQ); expect upstream 401s right after signing up for one.

## Future / V2

City-name lookup with geocoding, `lang` parameter, multiple endpoints
(forecast), `X-RateLimit-*` headers, quota refunds on upstream failure, cache
stampede protection, a usage-reporting endpoint.
