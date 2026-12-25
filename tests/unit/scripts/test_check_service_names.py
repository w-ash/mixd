"""The check that keeps service names out of the application and the domain."""

from pathlib import Path

import pytest

from scripts import check_service_names as check

LISTED = "src/domain/listed.py"
NEW = "src/application/new.py"


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A repository with two connector packages and one listed file."""
    for service in ("lastfm", "newtunes"):
        package = tmp_path / "src/infrastructure/connectors" / service
        package.mkdir(parents=True)
        (package / "__init__.py").touch()
    for folder in ("src/application", "src/domain"):
        (tmp_path / folder).mkdir(parents=True)
    (tmp_path / LISTED).write_text('SERVICE = "lastfm"\n')
    return tmp_path


BASELINE: dict[str, check.Entry] = {LISTED: {"count": 1, "stays": "It is history."}}


def _problems(repo: Path) -> list[str]:
    """The files that the check complains about."""
    found = check.problems(check.count_names(repo), BASELINE)
    return [problem.split(" ", 1)[0] for problem in found]


def test_what_is_listed_passes(repo: Path):
    assert _problems(repo) == []


@pytest.mark.parametrize("path", [LISTED, NEW])
@pytest.mark.parametrize(
    "code",
    [
        'SOURCE = "newtunes"',
        'SOURCE = f"newtunes:{1}"',
        "NEWTUNES_LIMIT = 3",
        "class NewtunesReader: ...",
        "from x import newtunes_client",
        'TEXT = "Your Last.fm plays"',
    ],
)
def test_a_new_name_fails_in_a_listed_file_and_in_a_new_one(
    repo: Path, path: str, code: str
):
    with (repo / path).open("a") as file:
        _ = file.write(code + "\n")

    assert _problems(repo) == [path]


@pytest.mark.parametrize(
    "text",
    [
        '"""Newtunes says so."""\n',
        'def f():\n    """Newtunes says so."""\n',
        'LIMIT = 3\n"""As Newtunes has it."""\n',
        "# Newtunes says so.\n",
    ],
)
def test_a_docstring_or_a_comment_may_name_a_service(repo: Path, text: str):
    (repo / NEW).write_text(text)

    assert _problems(repo) == []


def test_a_name_after_a_docstring_is_still_found(repo: Path):
    (repo / NEW).write_text('"""Newtunes says so."""\n\nSOURCE = "newtunes"\n')

    assert _problems(repo) == [NEW]


def test_a_baseline_above_the_count_fails_until_it_is_lowered(repo: Path):
    (repo / LISTED).write_text("SERVICE = None\n")
    counts = check.count_names(repo)

    assert _problems(repo) == [LISTED]
    assert check.lowered(counts, BASELINE) == {}


def test_lowering_never_raises_a_count(repo: Path):
    (repo / LISTED).write_text('SERVICES = ["lastfm", "newtunes"]\n')

    assert check.lowered(check.count_names(repo), BASELINE) == BASELINE


def test_an_entry_needs_a_reason(repo: Path):
    counts = check.count_names(repo)

    assert len(check.problems(counts, {LISTED: {"count": 1}})) == 1
