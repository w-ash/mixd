---
paths:
  - "src/domain/**"
---
# Domain Layer Rules

- A constant that encodes a business rule (tolerance, threshold, priority) is a module-level `Final` in the domain file that owns the concept, not in `src/config/constants.py`: the domain imports no config.
- A repository interface is a `Protocol` with no implementation.
- A transform that needs plays, tags, or metrics reads them from the `TrackList.metadata` that it is handed. Enrichment happens upstream.
