"""Bounded subprocess execution that streams every line to the terminal and keeps nothing."""

import contextlib
import os
import signal
import subprocess
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO

from tools.device_detection.firmware_events import redact
from tools.device_detection.hardware_registry import hardware_ports

ROOT = Path(__file__).resolve().parents[2]
STDOUT = "stdout"
STDERR = "stderr"
TIMEOUT_CODE = 124
MISSING_CODE = 127
FUSER_UNUSED = 1
JOIN_SECONDS = 2.0
READ_CHUNK = 65536
Emit = Callable[[str, str, str], None]


@dataclass(frozen=True)
class Command:
    """One bounded child process; ``binary_stdout`` keeps raw output off the terminal."""

    name: str
    argv: list[str]
    timeout: float | None
    stdin: bytes | None = None
    binary_stdout: bool = False
    env: Mapping[str, str] = field(default_factory=dict)
    cwd: Path = ROOT


@dataclass(frozen=True)
class CommandResult:
    """Exit code and full captured output of one finished command."""

    name: str
    code: int
    stdout: bytes
    stderr: bytes


def terminal_emit(source: str, stream: str, line: str) -> None:
    """Print one labeled line immediately."""
    print(f"[{source}:{stream}] {redact(line)}", flush=True)


def enrolled_ports() -> Mapping[str, str]:
    """Load stable port hints from this repository's hardware registry."""
    return hardware_ports(ROOT / "hardware" / "enrollment.toml")


def _drain(source: IO[bytes], command: Command, stream: str, emit: Emit, sink: list[bytes]) -> None:
    quiet = stream == STDOUT and command.binary_stdout
    for chunk in iter(source.readline if not quiet else lambda: source.read(READ_CHUNK), b""):
        sink.append(chunk)
        if not quiet:
            emit(command.name, stream, chunk.decode(errors="replace").rstrip("\r\n"))


def _spawn(command: Command) -> subprocess.Popen[bytes]:
    return subprocess.Popen(  # noqa: S603 -- argv list, no shell
        command.argv,
        cwd=command.cwd,
        stdin=subprocess.PIPE if command.stdin is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
        env={**os.environ, **command.env},
    )


def _reap(process: subprocess.Popen[bytes]) -> None:
    with contextlib.suppress(ProcessLookupError):
        os.killpg(process.pid, signal.SIGKILL)
    process.wait()


def run_command(command: Command, emit: Emit) -> CommandResult:
    """Run ``command``, stream its lines through ``emit`` and return what it produced."""
    try:
        process = _spawn(command)
    except OSError as exc:
        message = f"{type(exc).__name__}: {exc}"
        emit(command.name, STDERR, message)
        return CommandResult(command.name, MISSING_CODE, b"", (message + "\n").encode())
    out: list[bytes] = []
    err: list[bytes] = []
    readers = [
        threading.Thread(target=_drain, args=(stream, command, label, emit, sink), daemon=True)
        for stream, label, sink in ((process.stdout, STDOUT, out), (process.stderr, STDERR, err))
        if stream is not None
    ]
    for reader in readers:
        reader.start()
    if command.stdin is not None and process.stdin is not None:
        with contextlib.suppress(BrokenPipeError), process.stdin:
            process.stdin.write(command.stdin)
    try:
        code = process.wait(timeout=command.timeout)
    except subprocess.TimeoutExpired:
        code = TIMEOUT_CODE
    _reap(process)
    for reader in readers:
        reader.join(timeout=JOIN_SECONDS)
    return CommandResult(command.name, code, b"".join(out), b"".join(err))


def port_unowned(port: str) -> bool:
    """Return whether fuser can confirm the adapter has no owner."""
    result = run_command(Command("owners", ["fuser", port], 10.0), lambda *_: None)
    return result.code == FUSER_UNUSED and not result.stderr


def check_port_owners(emit: Emit) -> list[str]:
    """Return roles whose enrolled port is held by another process."""
    held = []
    for role, port in enrolled_ports().items():
        result = run_command(Command(f"owners-{role}", ["fuser", port], 10.0), emit)
        if result.code != FUSER_UNUSED:
            held.append(role)
    return held
