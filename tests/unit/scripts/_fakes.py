"""Run a shell script from ``scripts/`` with fakes in place of its commands."""

from collections.abc import Mapping
import os
from pathlib import Path
import subprocess

_SCRIPTS = Path(__file__).resolve().parents[3] / "scripts"


def run_with_fakes(
    script: str, directory: Path, fakes: Mapping[str, str], **env: str
) -> subprocess.CompletedProcess[str]:
    """Run ``script`` with the ``fakes`` (command to bash source) first on ``PATH``.

    The fakes find ``directory``, where they can keep state, in ``$FAKES``.
    """
    for command, source in fakes.items():
        path = directory / command
        path.write_text(f"#!/bin/bash\n{source}")
        path.chmod(0o755)
    return subprocess.run(
        [str(_SCRIPTS / script)],
        capture_output=True,
        text=True,
        env={
            "FAKES": str(directory),
            "PATH": f"{directory}:{os.environ['PATH']}",
            **env,
        },
        check=False,
        timeout=60,
    )
