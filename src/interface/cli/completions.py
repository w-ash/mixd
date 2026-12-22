"""Shell completion callbacks for CLI arguments.

Completion callbacks must be synchronous (Click limitation). Returns [] on any
error so completion never crashes the shell.
"""

import contextlib
from typing import cast


def complete_workflow_id(incomplete: str) -> list[tuple[str, str]]:
    """Complete workflow IDs and slugs from the database."""
    completions: list[tuple[str, str]] = []
    with contextlib.suppress(Exception):
        from src.interface.cli.cli_helpers import get_cli_user_id
        from src.interface.cli.sync_db import read_as_user

        user_id = get_cli_user_id()
        with read_as_user(user_id) as conn:
            rows = conn.execute(
                "SELECT id, name, definition->>'id' FROM workflows WHERE user_id = %s",
                (user_id,),
            ).fetchall()

        for row in rows:
            typed_row = cast("tuple[int, str, str | None]", row)
            row_id = str(typed_row[0])
            name = typed_row[1]
            slug = typed_row[2] or ""
            # Add numeric ID completion
            if row_id.startswith(incomplete):
                completions.append((row_id, name))

            # Add slug completion from definition JSON
            if slug and slug.startswith(incomplete):
                completions.append((slug, name))

    return completions
