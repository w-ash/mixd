---
paths:
  - "src/infrastructure/**"
---
# Infrastructure Layer Rules

## Database
- Convert SQLAlchemy models to domain entities before you return them.
- Load every collection with `selectinload()`; `joinedload()` is only for many-to-one, where it can't multiply rows. Relationships are `lazy="raise_on_sql"`: if a query starts to raise, add the loader option and leave the relationship as it is.
- Parallel tasks never share a session. Each gets its own from `execute_use_case()`, or from `execute_service()` in a workflow node.

## Connectors
- A client extends `BaseAPIClient` and calls `_api_call("op_name", impl, *args)`, with a policy from `_shared/retry_policies.py`, so that retries follow the `ErrorClassifier`.
- Validate each response into a Pydantic model of the connector's `models.py` in the client. Only typed models go on to conversion and matching.
- A connector implements `aclose()` and closes its client, or the unit of work leaks the pool.
- A connector with a likes capability declares `likes` (`LikeTraits`) and adds a sample to `tests/fixtures/service_likes.py`. One that enriches songs declares `matching_provider_factory`.
- **Never change how an importer spells `connector_track_identifier`.** It is part of the play ledger's unique key, so a new spelling stores every play twice.
- **An empty page of a service's list is the end only if the service says so.** Raise when the answer has no list, or an empty one before the total, because the import would count as complete and never read the rest.
- **A refused token ends only the sign-in that holds it.** Pass the refused secret to `mark_rejected`, which leaves a newer stored sign-in alone; mixd goes on with that one, and says Reconnect only if there is none.
