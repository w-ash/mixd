"""A release tag starts a production deploy, so it must wait for CI.

The script runs for real, with ``git`` and ``gh`` as fakes on ``PATH``.
"""

import os
from pathlib import Path
import subprocess

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "deploy.sh"

_GIT = """\
#!/bin/bash
case $1 in
  describe) echo v1.2.3 ;;
  rev-parse) echo abc123 ;;
  push) echo "push $3" >>"$FAKES/calls" ;;
esac
"""
# The run of a workflow has the workflow's name as its id.
_GH = """\
#!/bin/bash
[ "$2" = list ] && { echo "$4"; exit; }
[ "$2" = watch ] && { echo "watch $3" >>"$FAKES/calls"; [ "$3" != "$FAILS" ]; }
"""


def _deploy(fakes: Path, *, fails: str = "") -> tuple[int, list[str]]:
    for name, source in (("git", _GIT), ("gh", _GH)):
        (fakes / name).write_text(source)
        (fakes / name).chmod(0o755)
    result = subprocess.run(
        [str(SCRIPT)],
        capture_output=True,
        env={
            "FAKES": str(fakes),
            "FAILS": fails,
            "PATH": f"{fakes}:{os.environ['PATH']}",
        },
        check=False,
        timeout=30,
    )
    return result.returncode, (fakes / "calls").read_text().splitlines()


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
