# Veyra Free Fire Likes API

The Telegram command `/like`, Fire Arena Mini App and approved REST clients use the same PostgreSQL service for UTC quotas, request history and duplicate prevention. The API runs alongside the existing store on Render.

## Provider availability

The public reference commit `db13a50` sends a GET request to the placeholder `https://your-free-fire-like-api-domain/like` with `uid` and `server_name`. Static inspection of the packed code found Telegram webhook and polling setup. The source does not identify a usable supplier, authorization, credentials or public service terms. There is no configured production upstream. [Reference source](https://github.com/itz-paglu/Free-Fire-Like-Bot/blob/db13a50163a3b9b455f1e4a23e609a433a0c0a7e/main.py#L74-L85)

Before activating real likes, obtain the supplier's authorization to submit Free Fire likes, the documented HTTPS endpoint and method, credentials, permitted regions, quotas and response semantics. Include its rules for request retries or upstream idempotency. Obtain separate documentation if the supplier offers player lookup or a read-only health endpoint. No player lookup endpoint is enabled by the current adapter.

### Configure an authorized supplier

Set these variables in Render after verifying the supplier in an isolated environment.

| Variable | Value |
| --- | --- |
| `LIKES_PROVIDER_MODE` | Use `live` with an approved supplier. Use `disabled` to disable submission at startup. |
| `LIKES_API_PROVIDER` | Supplier name. |
| `LIKES_API_URL` | Exact authorized HTTPS endpoint without credentials in the URL. |
| `LIKES_API_TOKEN` | Supplier credential. |
| `LIKES_API_AUTH_HEADER` and `LIKES_API_AUTH_PREFIX` | Header and optional prefix specified by the supplier. |
| `LIKES_API_REGIONS` | Comma-separated approved subset of BD, IND, BR, ID, US, SG, TH, ME, PK and EU. |
| `LIKES_API_HEALTH_URL` | Optional documented read-only HTTPS endpoint. It must have the same origin and a different path from the submission endpoint. |

The adapter accepts suppliers with the reference-shaped contract. It sends GET parameters `uid` and `server_name` and requires an integer `status` of 1 for confirmation. Optional receipt fields include `UID`, `Region`, `PlayerNickname`, `LikesbeforeCommand`, `LikesafterCommand` and `LikesGivenByAPI`. Confirm that the supplier's status and error meanings match the adapter. Use the `LikesProvider` interface in `likes.py` for a different documented contract.

## Authentication

The Mini App sends `X-Telegram-Init-Data`. Other approved clients use `Authorization` with a Bearer key. Use one method per request.

To authorize a machine client, generate a random URL-safe key locally with `secrets.token_urlsafe(32)`. Set `VEYRA_LIKES_CLIENTS` to a JSON object mapping each lowercase SHA-256 hex digest of the key to an existing, authorized Telegram user ID. Store the raw key in the client's secret manager. A mapped account must open the Mini App to register. Removing its digest and redeploying revokes the key. The key grants access to that account's likes submission and history endpoints. Telegram channel requirements, bans and shared quotas still apply.

## Endpoints

| Method and path | Behavior |
| --- | --- |
| `POST /api/like` | Submit one request. Send `uid` as a 5–20 digit string and `region` as a supported code. Send a UUIDv4 `Idempotency-Key` header or `request_id` in JSON. If you send both, they must match. |
| `GET /api/like/requests` | List the caller's requests, newest first. Optional `limit` from 1 to 50. |
| `GET /api/like/requests/{id}` | Read one request owned by the caller. |
| `GET /health/likes` | Read public service health and supplier availability. |
| `GET` or `POST /api/admin/likes-settings` | Telegram admins can view usage and health, set the daily quota and required channels, or pause new requests. |
| `POST /api/admin/likes-provider/check` | Telegram admins can check an explicitly configured read-only supplier endpoint once per minute. |

Example POST with the client key in a local environment variable.

    curl --request POST "$VEYRA_BASE_URL/api/like" \
      --header "Authorization: Bearer $VEYRA_LIKES_TOKEN" \
      --header 'Content-Type: application/json' \
      --header 'Idempotency-Key: 88a996a6-0adf-4e4b-9c3b-800d626b9aa6' \
      --data '{"uid":"123456789","region":"BD"}'

The API returns HTTP 200 for a saved terminal result. Check `confirmed` and `status` for the delivery outcome. HTTP 202 is an in-progress replay. The `Location` header points to the saved request. Resend the same key after a client timeout to recover the existing result. Reusing it for a different UID or region returns HTTP 409.

Validation and authentication errors carry `error` and `code` fields. An unavailable supplier returns HTTP 503 with `provider_unavailable` and creates no request. Rate limiting returns HTTP 429 with `Retry-After`. Each account has ten submission attempts per minute across the clients, plus its daily quota. Explicit supplier rejections release the daily slot. Ambiguous responses and timeouts stay unverified. The service never retries them automatically.

## Local development

Use an isolated local database and start Flask on loopback. Set `VEYRA_ENV=development` and `LIKES_PROVIDER_MODE=mock` with `APP_URL` unset. The development provider makes no network requests and marks receipts with status `development_mock`, `test_only: true` and `confirmed: false`. Requesting mock mode on Render or with a public `APP_URL` disables likes.

## Hosting and monitoring

Telegram's official webhook docs describe delivery to an HTTPS backend operated by the developer or a hosting provider. No first-party Telegram Serverless runtime was verified for this project. The existing Render service, PostgreSQL database and `/health` liveness check are retained. [Telegram webhook guide](https://core.telegram.org/bots/webhooks)

`GET /health/likes` reports database health separately from supplier availability. A configured adapter begins with `not_checked`. Real calls and authorized probes record the last observed state, timestamp and source in PostgreSQL. Observations older than 30 minutes are marked stale. A successful health probe verifies that the documented status endpoint responded. Use Admin → Settings to see the latest observation or pause free requests.
