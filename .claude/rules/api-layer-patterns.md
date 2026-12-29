---
paths:
  - "src/interface/api/**"
---
# API Layer Rules

The `api-contracts` skill has the envelopes, error codes, SSE events, and confirm tokens. Read it before you add or change an endpoint.

- A new GET revalidates by default. `max-age` is only for a catalog that never changes at runtime: add it to `_CACHE_POLICIES` in `caching.py`, with the reason.
- A preview endpoint is a GET without side effects (`.../sync/preview`). `POST /workflows/{id}/preview` is not: see "Preview use cases" in `application-patterns.md`.
- PATCH takes only the fields that change, and returns the whole resource.
