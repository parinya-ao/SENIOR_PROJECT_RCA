"""Subprocess output is streamed to the terminal and never persisted."""

import os
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from tools.adapters import commands
from tools.adapters.commands import Command, CommandResult

PYTHON = sys.executable


def _collect() -> tuple[list[tuple[str, str, str]], commands.Emit]:
    seen: list[tuple[str, str, str]] = []

    def emit(source: str, stream: str, line: str) -> None:
        seen.append((source, stream, line))

    return seen, emit


def _python(name: str, source: str, **fields: Any) -> Command:
    return Command(name, [PYTHON, "-c", source], 10.0, **fields)


def test_both_streams_are_labeled_and_captured() -> None:
    """Stdout and stderr reach the emitter separately with their stream label."""
    seen, emit = _collect()
    source = "import sys; print('out'); print('err', file=sys.stderr)"
    result = commands.run_command(_python("child", source), emit)
    assert result == CommandResult("child", 0, b"out\n", b"err\n")
    assert ("child", "stdout", "out") in seen
    assert ("child", "stderr", "err") in seen


def test_binary_stdout_is_captured_but_never_emitted() -> None:
    """Memory dumps can contain secrets; they are returned, not printed."""
    seen, emit = _collect()
    source = "import sys; sys.stdout.buffer.write(bytes([0, 255, 65, 10, 66]))"
    result = commands.run_command(_python("dump", source, binary_stdout=True), emit)
    assert result.stdout == bytes([0, 255, 65, 10, 66])
    assert [item for item in seen if item[1] == "stdout"] == []


def test_stdin_bytes_are_delivered() -> None:
    """Immediate input reaches the child without a temporary file."""
    _, emit = _collect()
    source = "import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())"
    result = commands.run_command(
        _python("echo", source, stdin=b"journal", binary_stdout=True), emit
    )
    assert result.stdout == b"journal"


def test_timeout_kills_the_whole_process_group() -> None:
    """A hung child and its grandchild are gone after the deadline."""
    seen, emit = _collect()
    source = (
        "import subprocess, sys, time\n"
        "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        "print(p.pid, flush=True)\n"
        "time.sleep(60)\n"
    )
    command = Command("hung", [PYTHON, "-c", source], 1.0)
    result = commands.run_command(command, emit)
    assert result.code == commands.TIMEOUT_CODE
    grandchild = int(next(line for _, stream, line in seen if stream == "stdout"))
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline and _alive(grandchild):
        time.sleep(0.05)
    assert not _alive(grandchild)


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        state = Path(f"/proc/{pid}/status").read_text().split("State:")[1].split()[0]
    except ProcessLookupError, FileNotFoundError:
        return False
    return state != "Z"


def test_missing_executable_is_reported_not_raised() -> None:
    """A tool that is not installed becomes exit 127 with its reason on stderr."""
    seen, emit = _collect()
    result = commands.run_command(Command("ghost", ["/nonexistent/tool"], 5.0), emit)
    assert result.code == commands.MISSING_CODE
    assert any(stream == "stderr" for _, stream, _ in seen)


def test_running_a_command_creates_no_files(tmp_path: Path) -> None:
    """Capturing output must not touch the working tree."""
    _, emit = _collect()
    command = _python("quiet", "import sys; print('x'); print('y', file=sys.stderr)", cwd=tmp_path)
    commands.run_command(command, emit)
    assert list(tmp_path.iterdir()) == []


def test_environment_is_passed_to_the_child() -> None:
    """Per-command environment overrides reach the child."""
    _, emit = _collect()
    source = "import os; print(os.environ['HIL_PROBE'])"
    result = commands.run_command(_python("env", source, env={"HIL_PROBE": "seen"}), emit)
    assert result.stdout == b"seen\n"


def test_terminal_emit_hides_secret_fields_and_keeps_digests(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Printed subprocess lines mask key fields only."""
    secret = "b2" * 32
    commands.terminal_emit("avrdude", "stderr", f"key={secret}")
    commands.terminal_emit("hil", "stdout", f"Approval digest {secret}")
    printed = capsys.readouterr().out
    assert f"key={secret}" not in printed
    assert f"Approval digest {secret}" in printed
