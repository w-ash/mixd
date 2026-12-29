---
paths:
  - "src/interface/**"
---
# Interface Layer Rules

Data access goes through `execute_use_case()`; the CLI bridges to it with `run_async()`. The exceptions are the `ignored_imports` in `pyproject.toml`. A new one needs its reason there and a place in one of these groups; otherwise grow a port.

- **Credential surfaces** (sign-ins, tokens, pasted keys, the account's address, the OAuth server): web and CLI share one infrastructure helper. A pasted key is checked live before it is stored, and no response returns a stored one.
- **Registry metadata**: static facts that a connector declares, such as a track's web page.
- **Operational probes**: `routes/health.py` touches the database only when asked (`?deep=true`, `?busy=true`), because a probe on a timer would keep it awake.
- **Composition root**: the lifespan in `api/app.py` may import infrastructure to start and stop the process (`finish_renewals()`, `aclose_all_adapters()`). Work on rows goes through a use case or a credential surface, and the lifespan never makes a session for someone else.

Guards for the credential surfaces:
- A session opened outside a use case declares whose it is, with `user_context` or `system_context()`. Without that, the default-user guard refuses it on a hosted database.
- The `oauth_*` tables of the OAuth server have no row-level security, and `/token` runs with no session user, so every query there names the `user_id` or the primary key.
- An answer of the sign-in service that isn't listed proves nothing: refuse the address change.
