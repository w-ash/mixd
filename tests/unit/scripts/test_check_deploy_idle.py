"""The deploy gate lets a deploy through only when it cannot cut off an import.

The script runs for real. ``curl``, ``flyctl``, ``date`` and ``sleep`` are fakes
on ``PATH``: the clock moves only when the script sleeps, and each poll reads the
next scripted line. An empty line makes the command fail.
"""

import os
from pathlib import Path
import subprocess

import pytest

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "check_deploy_idle.sh"

IDLE = '{"busy": false, "stale_running_operation_runs": 0}'
BUSY = '{"busy": true}'
NO_ANSWER = ""
RUNNING = '[{"state": "started"}, {"state": "stopped"}]'
STOPPED = '[{"state": "stopped"}]'
FLYCTL_FAILS = ""

_NEXT_LINE = """\
#!/bin/bash
echo "${0##*/}" >>"$FAKES/calls"
line=$(sed -n "$(($(cat "$FAKES/clock") / 30 + 1))p" "$FAKES/${0##*/}.lines")
[ -n "$line" ] && echo "$line"
"""
_FAKES = {
    "curl": _NEXT_LINE,
    "flyctl": _NEXT_LINE,
    "date": '#!/bin/bash\ncat "$FAKES/clock"\n',
    "sleep": '#!/bin/bash\necho $(($(cat "$FAKES/clock") + $1)) >"$FAKES/clock"\n',
}


class Gate:
    """Run the script. The last scripted line of each command repeats."""

    def __init__(self, fakes: Path) -> None:
        self.fakes = fakes
        for name, source in _FAKES.items():
            (fakes / name).write_text(source)
            (fakes / name).chmod(0o755)
        (fakes / "clock").write_text("0")

    def run(self, answers: list[str], machines: list[str]) -> tuple[int, str]:
        for name, lines in (("curl", answers), ("flyctl", machines)):
            padded = lines + lines[-1:] * 100
            (self.fakes / f"{name}.lines").write_text("\n".join(padded))
        result = subprocess.run(
            [str(SCRIPT)],
            capture_output=True,
            text=True,
            env={
                "FAKES": str(self.fakes),
                "PATH": f"{self.fakes}:{os.environ['PATH']}",
            },
            check=False,
            timeout=60,
        )
        return result.returncode, result.stdout

    @property
    def seconds_waited(self) -> int:
        return int((self.fakes / "clock").read_text())

    @property
    def calls(self) -> list[str]:
        return (self.fakes / "calls").read_text().split()


@pytest.fixture
def gate(tmp_path: Path) -> Gate:
    return Gate(tmp_path)


@pytest.mark.parametrize(
    "answer",
    [
        pytest.param(BUSY, id="busy"),
        pytest.param('{"busy": true, "busy_probe_error": "X"}', id="probe-error"),
        pytest.param(NO_ANSWER, id="timeout-or-5xx"),
        pytest.param("<html>Bad gateway</html>", id="html"),
        pytest.param('{"status": "ok"}', id="missing-field"),
    ],
)
def test_waits_until_the_app_says_it_is_idle(gate: Gate, answer: str) -> None:
    code, _ = gate.run([answer, BUSY, IDLE], [RUNNING])

    assert (code, gate.seconds_waited) == (0, 60)


def test_warns_about_runs_that_were_counted_as_dead(gate: Gate) -> None:
    code, output = gate.run(
        ['{"busy": false, "stale_running_operation_runs": 2}'], [RUNNING]
    )

    assert code == 0
    assert "::warning::2 run(s)" in output


def test_a_stopped_app_deploys_without_a_request_that_would_wake_it(
    gate: Gate,
) -> None:
    code, _ = gate.run([NO_ANSWER], [STOPPED])

    assert (code, gate.calls) == (0, ["flyctl"])


def test_stopping_a_hung_app_releases_a_waiting_deploy(gate: Gate) -> None:
    code, _ = gate.run([NO_ANSWER], [RUNNING, STOPPED])

    assert (code, gate.seconds_waited) == (0, 30)


@pytest.mark.parametrize(
    ("answer", "machines"),
    [
        pytest.param(BUSY, RUNNING, id="long-import"),
        pytest.param(NO_ANSWER, RUNNING, id="hung-app"),
        pytest.param(NO_ANSWER, FLYCTL_FAILS, id="flyctl-fails"),
    ],
)
def test_refuses_the_deploy_after_30_minutes(
    gate: Gate, answer: str, machines: str
) -> None:
    code, output = gate.run([answer], [machines])

    assert (code, gate.seconds_waited) == (1, 1800)
    assert "::error::Deploy refused" in output
