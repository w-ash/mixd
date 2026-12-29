---
paths:
  - "src/**/*.py"
  - "tests/**/*.py"
---
# Python Conventions

- `uuid7()` for database ids, `uuid4()` only for random ones.
- `asyncio.TaskGroup`, not `asyncio.gather()`, so that a failure cancels the siblings.
- `get_logger(__name__).bind(service="...")`, not `logging.getLogger()`. Bind context with `with logging_context(key=value):`, and log an exception with `exc_info=True`.
- `TypeIs` for a type guard, not `hasattr()` with an ignore.
- `TYPE_CHECKING` only to break a circular import.
- Fix a lint or type warning in the code. A suppression that is really needed, such as for third-party stubs, needs the user's OK first. Approved already: `# pyright: ignore[reportAny]` in a repository that looks up a column by name (`getattr(self.model_class, field)`). `scripts/check_ratchet.sh` caps the counts.
