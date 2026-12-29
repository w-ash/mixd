---
paths:
  - "scripts/**"
---
# Script Rules

- **A script writes to whatever `DATABASE_URL` names, which is production by default.** One that changes data prints its plan and changes nothing without `--apply`.
- A script that must see every user's rows connects as the table owner through `scripts/_owner_target.py`, which prints the target and asks before a write. Any other script takes a `--user`, because the app's role sees one user's rows.
- The name's prefix tells the intent: `diagnose_`, `check_`, `find_`, and `probe_` only read; `cleanup_`, `delete_`, and `backfill_` change data.
- A script that changes data, or that a gate runs, has tests in `tests/`. A throwaway diagnostic needs none.
