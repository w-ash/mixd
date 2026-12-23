"""A release tag starts a production deploy, so it must wait for CI.

The script runs for real, with ``git`` and ``gh`` as fakes.
"""

from pathlib import Path

from tests.unit.scripts._fakes import run_with_fakes

_GIT = """\
case $1 in
  describe) echo v1.2.3 ;;
  rev-parse) echo abc123 ;;
  push) echo "push ${*: -1}" >>"$FAKES/calls" ;;
esac
"""
# The run of a workflow has the workflow's name as its id.
_GH = """\
[ "$2" = list ] && { echo "$4"; exit; }
[ "$2" = watch ] && { echo "watch $3" >>"$FAKES/calls"; [ "$3" != "$FAILS" ]; }
"""


def _deploy(directory: Path, *, fails: str = "") -> tuple[int, list[str]]:
    fakes = {"git": _GIT, "gh": _GH}
    result = run_with_fakes("deploy.sh", directory, fakes, FAILS=fails)
    return result.returncode, (directory / "calls").read_text().splitlines()


def test_the_tag_is_pushed_after_ci_passes(tmp_path: Path) -> None:
    assert _deploy(tmp_path) == (
        0,
        ["push main", "watch ci.yml", "push v1.2.3", "watch release.yml"],
    )


def test_a_failed_ci_run_stops_before_the_tag(tmp_path: Path) -> None:
    assert _deploy(tmp_path, fails="ci.yml") == (1, ["push main", "watch ci.yml"])


def test_a_failed_release_is_a_failed_deploy(tmp_path: Path) -> None:
    code, _ = _deploy(tmp_path, fails="release.yml")

    assert code == 1
