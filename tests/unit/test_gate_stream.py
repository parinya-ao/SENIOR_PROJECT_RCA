"""The offline gate streams to the terminal and writes no report files."""

import sys
from pathlib import Path

import pytest

from tools.quality import gate

PYTHON = sys.executable


def _step(name: str, source: str) -> gate.Step:
    return gate.Step(name, [PYTHON, "-c", source])


def _run(
    steps: list[gate.Step], monkeypatch: pytest.MonkeyPatch, root: Path
) -> tuple[list[str], list[gate.Result]]:
    seen: list[str] = []
    monkeypatch.setattr(gate, "ROOT", root)
    monkeypatch.setattr(gate, "SCRATCH_DIR", root / "scratch")
    results = gate.run(steps, lambda source, stream, line: seen.append(f"{source}:{stream}:{line}"))
    return seen, results


def test_passing_step_prints_one_summary_line_and_hides_its_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A green step is a single PASS line, not a wall of output."""
    seen, _ = _run([_step("ok", "print('chatter')")], monkeypatch, tmp_path)
    assert any(line.startswith("gate:stdout:PASS ok") for line in seen)
    assert not any("chatter" in line for line in seen)


def test_failing_step_replays_its_output_and_fails_the_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A red step shows why it failed, and a later step still runs."""
    steps = [
        _step("bad", "import sys; print('boom'); print('why', file=sys.stderr); sys.exit(3)"),
        _step("after", "print('x')"),
    ]
    seen, results = _run(steps, monkeypatch, tmp_path)
    assert any(line.startswith("gate:stdout:FAIL bad") for line in seen)
    assert "bad:stdout:boom" in seen
    assert "bad:stderr:why" in seen
    assert any(line.startswith("gate:stdout:PASS after") for line in seen)
    assert [result.exit_code for result in results] == [3, 0]
    assert gate.exit_code(results) == 1


def test_running_the_gate_writes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """No report.json, no per-step logs."""
    _run([_step("ok", "print('x')")], monkeypatch, tmp_path)
    assert [path.name for path in tmp_path.iterdir()] == []


def test_offline_result_is_bound_to_the_artifact_digest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A green gate yields a result carrying the digest it was run against."""
    monkeypatch.setattr(gate, "ROOT", tmp_path)
    monkeypatch.setattr(gate, "check_steps", lambda: [_step("ok", "print('x')")])
    result = gate.offline_result(lambda: "abc", lambda *_: None)
    assert (result.passed, result.manifest_sha256, result.failed) == (True, "abc", ())


def test_offline_result_fails_when_artifacts_change_during_the_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A manifest edited while the gate ran invalidates the result."""
    monkeypatch.setattr(gate, "ROOT", tmp_path)
    monkeypatch.setattr(gate, "check_steps", lambda: [_step("ok", "print('x')")])
    digests = iter(["one", "two"])
    result = gate.offline_result(lambda: next(digests), lambda *_: None)
    assert not result.passed
    assert result.failed == ("artifacts-changed-during-gate",)


def test_offline_result_lists_failing_steps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A red step makes the result fail and names the step."""
    monkeypatch.setattr(gate, "ROOT", tmp_path)
    monkeypatch.setattr(gate, "check_steps", lambda: [_step("bad", "import sys; sys.exit(1)")])
    result = gate.offline_result(lambda: "abc", lambda *_: None)
    assert (result.passed, result.failed) == (False, ("bad",))
