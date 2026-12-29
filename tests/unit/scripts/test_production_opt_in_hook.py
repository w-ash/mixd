"""The PreToolUse hook that asks before Claude opts in to the production database.

The command is read from ``.claude/settings.json`` and gets JSON on stdin, as Claude
Code runs it.
"""

import json
from pathlib import Path
import subprocess

import pytest

SETTINGS = Path(__file__).resolve().parents[3] / ".claude" / "settings.json"


def _run(command: str) -> str:
    groups = json.loads(SETTINGS.read_text())["hooks"]["PreToolUse"]
    [hook] = [h for g in groups if g["matcher"] == "Bash" for h in g["hooks"]]
    result = subprocess.run(
        ["/bin/sh", "-c", hook["command"]],
        input=json.dumps({"tool_input": {"command": command}}),
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout


@pytest.mark.parametrize(
    "command",
    [
        "MIXD_USE_REMOTE_DB=1 uv run alembic upgrade head",
        "cd web && export MIXD_USE_REMOTE_DB=1; pnpm dev",
        "sh -c 'MIXD_USE_REMOTE_DB=1 mixd stats'",
        "mixd-prod stats",
    ],
)
def test_asks_when_a_command_opts_in(command: str):
    decision = json.loads(_run(command))["hookSpecificOutput"]
    assert decision["hookEventName"] == "PreToolUse"
    assert decision["permissionDecision"] == "ask"


def test_is_silent_for_a_local_command():
    assert _run("uv run alembic upgrade head") == ""
