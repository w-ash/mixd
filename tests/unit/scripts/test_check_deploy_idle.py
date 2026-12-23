"""The deploy gate lets a deploy through only when it cannot cut off an import.

The script runs for real. ``curl``, ``flyctl``, ``date`` and ``sleep`` are fakes:
the clock moves only when the script sleeps, and each poll reads the next scripted
line, of which the last repeats. An empty line makes the command fail.
"""

from pathlib import Path
from typing import NamedTuple

import pytest

from tests.unit.scripts._fakes import run_with_fakes

IDLE = '{"busy": false, "stale_running_operation_runs": 0}'
BUSY = '{"busy": true}'
NO_ANSWER = ""
RUNNING = '[{"state": "started"}, {"state": "stopped"}]'
STOPPED = '[{"state": "stopped"}]'
FLYCTL_FAILS = ""

# Builtins only, for speed: a refusal runs each fake 60 times.
_NEXT_LINE = """\
echo "${0##*/}" >>"$FAKES/calls"
read -r now <"$FAKES/clock"
for ((poll = 0; poll <= now / 30; poll++)); do
  read -r next && line=$next
done <"$FAKES/${0##*/}.lines"
[ -n "$line" ] && echo "$line"
"""
_FAKES = {
    "curl": _NEXT_LINE,
    "flyctl": _NEXT_LINE,
    "date": 'read -r now <"$FAKES/clock"; echo "$now"',
    "sleep": 'read -r now <"$FAKES/clock"; echo $((now + $1)) >"$FAKES/clock"',
}


class GateRun(NamedTuple):
    code: int
    output: str
    seconds_waited: int
    calls: list[str]


def _run_gate(directory: Path, answers: list[str], machines: list[str]) -> GateRun:
    (directory / "clock").write_text("0\n")
    for command, lines in (("curl", answers), ("flyctl", machines)):
        script = "".join(f"{line}\n" for line in lines)
        (directory / f"{command}.lines").write_text(script)
    result = run_with_fakes("check_deploy_idle.sh", directory, _FAKES)
    return GateRun(
        code=result.returncode,
        output=result.stdout,
        seconds_waited=int((directory / "clock").read_text()),
        calls=(directory / "calls").read_text().split(),
    )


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
def test_waits_until_the_app_says_it_is_idle(tmp_path: Path, answer: str) -> None:
    run = _run_gate(tmp_path, [answer, BUSY, IDLE], [RUNNING])

    assert (run.code, run.seconds_waited) == (0, 60)


def test_warns_about_runs_that_were_counted_as_dead(tmp_path: Path) -> None:
    run = _run_gate(
        tmp_path, ['{"busy": false, "stale_running_operation_runs": 2}'], [RUNNING]
    )

    assert run.code == 0
    assert "::warning::2 run(s)" in run.output


def test_a_stopped_app_deploys_without_a_request_that_would_wake_it(
    tmp_path: Path,
) -> None:
    run = _run_gate(tmp_path, [NO_ANSWER], [STOPPED])

    assert (run.code, run.calls) == (0, ["flyctl"])


def test_stopping_a_hung_app_releases_a_waiting_deploy(tmp_path: Path) -> None:
    run = _run_gate(tmp_path, [NO_ANSWER], [RUNNING, STOPPED])

    assert (run.code, run.seconds_waited) == (0, 30)


@pytest.mark.parametrize(
    ("answer", "machines"),
    [
        pytest.param(BUSY, RUNNING, id="long-import"),
        pytest.param(NO_ANSWER, FLYCTL_FAILS, id="hung-app-and-flyctl-fails"),
    ],
)
def test_refuses_the_deploy_after_30_minutes(
    tmp_path: Path, answer: str, machines: str
) -> None:
    run = _run_gate(tmp_path, [answer], [machines])

    assert (run.code, run.seconds_waited) == (1, 1800)
    assert "::error::Deploy refused" in run.output
