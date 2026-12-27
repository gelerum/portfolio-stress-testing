# LLM Gateway

Internal HTTP adapter for agent calls. [The proxy](gateway.py) exposes non-streaming `POST /v1/chat/completions` and `GET /healthz`. Health indicates process availability, not provider readiness. Requests require `model` and `messages`. `/v1/models` and `/v1/responses` are not implemented. Callers remain responsible for validating meaning, schema and permissions.

## Configure a backend

Set `LLM_*` in the root environment using [the template](../../.env.example). The Python project uses the standard library (`uv sync --project services/llm-gateway --locked`); the container installs Codex CLI separately through npm.

- **`LLM_BACKEND=openai`** (default): configure `LLM_UPSTREAM_BASE_URL` and `LLM_UPSTREAM_API_KEY`. Use HTTPS for external providers. Additional request fields such as `response_format` depend on upstream support.
- **`LLM_BACKEND=codex`**: set `LLM_CODEX_MODEL` to an available model and leave the upstream API key unset. `LLM_CODEX_REASONING_EFFORT` defaults to `medium`; `low`, `high` and `xhigh` depend on model support. The [adapter](codex_backend.py) uses the official app server over stdio with a separate login volume.

For Codex only, the operator can sign in once from the repository root:

```bash
docker compose -f compose.yaml --profile llm build llm-gateway
docker compose -f compose.yaml --profile llm run --rm --entrypoint codex llm-gateway login --device-auth
```

Complete device authorization personally. Never share the code or mount a personal agent profile. Session state lives in `llm-codex-home`; removing the volume requires a new login. Start the selected backend with `docker compose -f compose.yaml --profile llm up --build llm-gateway`.

In Codex mode the requested model must match the configuration. The adapter returns final text from a single-use conversation. Text messages and object-root `response_format.type=json_schema` are supported. The adapter checks for a JSON object; full schema validation belongs to the caller. History is rendered as text, so role semantics differ from the upstream API. Tools, images and streaming are not supported. One request can run at a time; a busy adapter returns 429 and missing login returns 503. There is no automatic paid API fallback.

## Trust and failure boundaries

Compose clients use `http://llm-gateway:8080/v1`. Keep this endpoint on a trusted network. Client-supplied authorization is not forwarded as the provider credential. A placeholder such as `internal` for SDK compatibility is not an identity. The proxy uses its configured upstream and does not follow redirects. Do not send sensitive holdings, secrets or private source data to a provider without authorization.

Bodies are limited to 256 KiB for requests and 2 MiB for responses. The HTTP proxy preserves upstream 400, 422 and 429 status codes, maps timeouts to 504 and other upstream HTTP failures to 502 without returning raw provider errors. Retry policy belongs to callers. Capacity planning must account for model latency and rate limits.

## Request logs

`docker compose -f compose.yaml logs -f llm-gateway` shows JSON `llm_request` entries with agent label, backend, status, bytes read, latency in milliseconds and available prompt, completion and total token counts. Missing measurements are `null`. The request logger omits prompts, responses and keys. `X-LLM-Agent` is a diagnostic label, not authentication. Use a lowercase letter followed by lowercase letters, digits or hyphens, at most 63 characters in total. Invalid or absent labels become `unknown`.

Compose stores a rotating copy in `llm-gateway-logs`: the current file plus five 10 MiB backups. Ordinary container recreation retains the volume; deleting it removes this history. Earlier stdout-only records are not imported. For a direct process, set `LLM_REQUEST_LOG_PATH` to a file in an existing directory.

```bash
docker compose -f compose.yaml exec llm-gateway tail -n 100 /var/log/llm-gateway/requests.jsonl
```
