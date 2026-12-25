#!/usr/bin/env python3
"""Service names stay in their packages: ``src/application`` and ``src/domain`` name none.

Usage:
    uv run python scripts/check_service_names.py            # check
    uv run python scripts/check_service_names.py --lower    # lower the baseline
    uv run python scripts/check_service_names.py --list     # show each name

Counts the names of the connector packages in identifiers and strings, "Last.fm" as
well as ``lastfm``. Comments and docstrings may name a service. A new package under
``src/infrastructure/connectors/`` is covered at once.

``service_names_baseline.json`` holds what is left, per file: the count, and why it is
there. ``stays`` gives a reason for good, ``until`` names the backlog story that takes
the names away. A count may only fall, and the baseline falls with it.

Exit code 1 on a name too many, and on a baseline that is higher than the count.
"""

import argparse
import ast
from collections.abc import Iterator, Mapping, Sequence
import io
import json
from pathlib import Path
import re
import sys
import tokenize
from typing import NotRequired, TypedDict

REPO = Path(__file__).resolve().parent.parent
BASELINE = Path(__file__).with_name("service_names_baseline.json")
CONNECTORS = Path("src/infrastructure/connectors")
CHECKED = (Path("src/application"), Path("src/domain"))

_READ = {
    tokenize.NAME,
    tokenize.STRING,
    tokenize.FSTRING_MIDDLE,
    tokenize.TSTRING_MIDDLE,
}


class Entry(TypedDict):
    """What is left in one file, and why: ``stays``, ``until``, or both."""

    count: int
    stays: NotRequired[str]
    until: NotRequired[str]


def service_names(repo: Path) -> list[str]:
    """The names of the connector packages."""
    return sorted(
        package.parent.name for package in (repo / CONNECTORS).glob("[!_]*/__init__.py")
    )


def _pattern(services: Sequence[str]) -> re.Pattern[str]:
    """Matches a service in any case, "Last.fm" as well as ``lastfm``."""
    spellings = (re.sub(r"fm$", r"\\.?fm", service) for service in services)
    return re.compile("|".join(spellings), re.IGNORECASE)


def names_in(source: str, services: Sequence[str]) -> Iterator[tuple[int, str]]:
    """Each service name in the code of one file, with its line."""
    docstrings = {
        (node.value.lineno, node.value.col_offset)
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Expr)
        and isinstance(node.value, ast.Constant)
        and isinstance(node.value.value, str)
    }
    pattern = _pattern(services)
    in_docstring = False
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        # A docstring can be several strings in a row.
        in_docstring = token.start in docstrings or (
            in_docstring and token.type in {tokenize.STRING, tokenize.NL}
        )
        if token.type in _READ and not in_docstring:
            for match in pattern.finditer(token.string):
                yield token.start[0], match.group()


def count_names(repo: Path) -> dict[str, int]:
    """How many service names each file has, without the files that have none."""
    services = service_names(repo)
    counts = {
        path.relative_to(repo).as_posix(): sum(
            1 for _ in names_in(path.read_text(), services)
        )
        for folder in CHECKED
        for path in sorted((repo / folder).rglob("*.py"))
    }
    return {path: count for path, count in counts.items() if count}


def problems(counts: Mapping[str, int], baseline: Mapping[str, Entry]) -> list[str]:
    """What is wrong, one line for each file."""
    found: list[str] = []
    for path in sorted(counts.keys() | baseline.keys()):
        count, entry = counts.get(path, 0), baseline.get(path)
        allowed = entry["count"] if entry else 0
        if count > allowed:
            found.append(
                f"{path} names a service {count} times, {allowed} allowed. Ask for a "
                "capability, or let the connector declare what you need."
            )
        elif count < allowed:
            found.append(
                f"{path} is down to {count} from {allowed}. Lower the baseline: "
                "uv run python scripts/check_service_names.py --lower"
            )
        if entry and not {"stays", "until"} & entry.keys():
            found.append(f"{path} needs a reason in the baseline: stays or until")
    return found


def lowered(
    counts: Mapping[str, int], baseline: Mapping[str, Entry]
) -> dict[str, Entry]:
    """The baseline with each count that fell. It never rises."""
    return {
        path: Entry({**entry, "count": min(entry["count"], counts[path])})
        for path, entry in baseline.items()
        if counts.get(path)
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Count service names in the core.")
    _ = parser.add_argument("--lower", action="store_true")
    _ = parser.add_argument("--list", action="store_true")
    arguments = parser.parse_args()
    counts = count_names(REPO)
    baseline: dict[str, Entry] = json.loads(BASELINE.read_text())

    if arguments.list:
        services = service_names(REPO)
        for path in counts:
            for line, name in names_in((REPO / path).read_text(), services):
                print(f"{path}:{line}: {name}")
        return 0
    if arguments.lower:
        baseline = lowered(counts, baseline)
        _ = BASELINE.write_text(json.dumps(baseline, indent=2) + "\n")

    found = problems(counts, baseline)
    for problem in found:
        print(problem)
    print(f"check_service_names: {sum(counts.values())} left in {len(counts)} files")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
