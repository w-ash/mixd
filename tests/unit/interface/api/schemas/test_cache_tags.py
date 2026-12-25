"""The cache-tag coverage contract, enforced in CI (v0.11.4).

Every operation that can be launched must declare which resource families it
stales, so the web client invalidates from what the server says rather than from
a key list each trigger callsite guessed. An import route that ships untagged
fails here — that is the whole guard, since ``touches_for`` is deliberately
silent on an unknown type.
"""

import ast
from collections import Counter
from pathlib import Path
from typing import get_args

from src.application.use_cases._shared.operation_groups import (
    OperationGroup,
    operation_types_in,
)
from src.application.use_cases._shared.sync_targets import (
    sync_operation_type,
    sync_targets,
)
import src.interface.api as api_pkg
from src.interface.api.schemas.cache_tags import (
    OPERATION_TOUCHES,
    SYNC_TOUCHES,
    CacheTag,
    touches_for,
)

# The calls that turn an ``operation_type`` into cache tags. ``launch_sse_operation``
# starts a tracked run; ``build_terminal_event`` is the other door — the workflow
# and import-queue terminals reach the client without ever launching one.
_TAGGED_CALLS = frozenset({
    "launch_sse_operation",
    "build_terminal_event",
    "push_terminal_best_effort",
})

_ALL_TOUCHES = (*OPERATION_TOUCHES.values(), *SYNC_TOUCHES.values())


def _discover_launched_operation_types() -> set[str]:
    """AST-scan the API package for ``operation_type=`` on tag-bearing calls.

    Uses ``ast`` rather than importing so discovery has no import side effects
    and matches exactly what a maintainer sees when grepping for the callsites.

    A callsite that names its operation type through a constant rather than a
    literal is resolved from that module's own assignments. Anything the scan
    still cannot read raises: silently skipping it would let the next
    indirection ship untagged behind a green test, which is the one failure this
    guard exists to prevent.
    """
    root = Path(api_pkg.__file__).parent
    found: set[str] = set()
    for path in root.rglob("*.py"):
        # The module defining both helpers only ever forwards its own parameter:
        # it declares no operation type, so scanning it would trip the guard.
        if path.name == "sse_operations.py":
            continue
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(path))
        # Module-level ``NAME = "literal"`` bindings, so a callsite may name its
        # operation type through a constant.
        consts: dict[str, str] = {
            target.id: node.value.value
            for node in tree.body
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant)
            for target in node.targets
            if isinstance(target, ast.Name) and isinstance(node.value.value, str)
        }
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = (
                func.attr
                if isinstance(func, ast.Attribute)
                else getattr(func, "id", None)
            )
            if name not in _TAGGED_CALLS:
                continue
            for kw in node.keywords:
                if kw.arg != "operation_type":
                    continue
                if isinstance(kw.value, ast.Constant):
                    found.add(str(kw.value.value))
                elif isinstance(kw.value, ast.Name) and kw.value.id in consts:
                    found.add(consts[kw.value.id])
                elif (
                    isinstance(kw.value, ast.Call)
                    and isinstance(kw.value.func, ast.Name)
                    and kw.value.func.id == sync_operation_type.__name__
                ):
                    # Covered by its own test: the names come from the registry.
                    continue
                else:
                    raise AssertionError(
                        f"{path}:{kw.value.lineno} names an operation whose "
                        "type this scan cannot resolve statically. Bind it to a "
                        "module-level string constant, or the cache-tag guard "
                        "cannot see it."
                    )
    return found


def test_every_launched_operation_type_has_tags() -> None:
    launched = _discover_launched_operation_types()
    assert launched, "AST scan found no tagged callsites — scan is broken"
    missing = launched - OPERATION_TOUCHES.keys()
    assert not missing, (
        f"Operations launched with no cache tags: {sorted(missing)}. "
        "Add a row to OPERATION_TOUCHES naming what the operation writes."
    )


def test_every_sync_has_tags() -> None:
    """A new connector's syncs are tagged by what they move, without an edit."""
    untagged = [t for t in sync_targets() if not touches_for(sync_operation_type(t))]
    assert not untagged


def test_every_tag_used_is_declared() -> None:
    declared = set(get_args(CacheTag))
    used = {tag for tags in _ALL_TOUCHES for tag in tags}
    assert used <= declared, f"Undeclared tags in use: {sorted(used - declared)}"


def test_unknown_operation_type_returns_empty() -> None:
    assert touches_for("no_such_operation") == ()


def test_no_row_is_empty() -> None:
    """An empty row reads as 'nothing to refresh', which no real run means.

    One assertion over the whole table rather than a case per row: the failure
    should name every offender at once, and the row count grows per connector.
    """
    rows = {**OPERATION_TOUCHES, **SYNC_TOUCHES}
    empty = sorted(key for key, tags in rows.items() if not tags)
    assert not empty, f"Operation types with no cache tags: {empty}"


def test_every_listed_operation_is_in_one_activity_group() -> None:
    """A type in no group vanishes from every filtered activity list.

    A preview is the one tagged operation that leaves no record to list.
    """
    grouped = Counter(
        t for group in get_args(OperationGroup) for t in operation_types_in(group)
    )
    syncs = {sync_operation_type(target) for target in sync_targets()}
    assert grouped == Counter((OPERATION_TOUCHES.keys() | syncs) - {"workflow_preview"})


# Families the client uses but no server operation can emit: they are dirtied by
# user writes (settings, assistant key, reviews) or never dirtied at all (the
# static workflow catalog). Pinned so a sixth is a deliberate edit rather than a
# row someone forgot to tag.
_CLIENT_ONLY_TAGS = {
    # Read with the tags of whatever can bring a track into the library.
    "albums",
    "assistant",
    "reviews",
    "settings",
    "workflow-catalog",
}


def test_declared_tags_no_operation_emits_are_the_known_client_only_set() -> None:
    emitted = {tag for tags in _ALL_TOUCHES for tag in tags}
    assert set(get_args(CacheTag)) - emitted == _CLIENT_ONLY_TAGS
