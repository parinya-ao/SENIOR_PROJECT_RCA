"""Serial capture of both boards through the UPDI terminal, with per-line provenance."""

import contextlib
import json
import os
import queue
import signal
import subprocess
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from tools.adapters.proof import ROOT, ProofRun, enrolled_ports

BAUD = "38400"
STDOUT = "stdout"
STDERR = "stderr"
Monitor = dict[str, Any]
Incoming = queue.Queue[tuple[str, str, bytes | None]]
TERMINATE_WAIT_S = 2


def _pump(
    proof: ProofRun, label: str, name: str, source: Any, output: Incoming
) -> None:
    """Copy one stream to its log and to the shared queue; ``None`` marks end of stream."""
    with (proof.run_dir / f"rf-monitor-{label}.{name}.log").open("wb") as log:
        for line in iter(source.readline, b""):
            log.write(line)
            log.flush()
            output.put((label, name, line))
    output.put((label, name, None))


def start_monitor(
    proof: ProofRun, label: str, port: str, output: Incoming, *, reset: bool = False
) -> Monitor:
    """Start one UPDI terminal process and pump its streams into ``output``."""
    argv = [
        "uv", "run", "--no-project", "python", "-u", "third_party/upditerm/upditerm.py",
        *(["-r"] if reset else []), port, BAUD,
    ]  # fmt: skip
    (proof.run_dir / f"rf-monitor-{label}.command.log").write_text(" ".join(argv) + "\n")
    process = subprocess.Popen(  # noqa: S603 -- fixed argv, no shell
        argv,
        cwd=ROOT,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        bufsize=0,
        start_new_session=True,
        env={**os.environ, "PYTHONUNBUFFERED": "1"},
    )
    threads = [
        threading.Thread(target=_pump, args=(proof, label, name, stream, output), daemon=True)
        for name, stream in ((STDOUT, process.stdout), (STDERR, process.stderr))
    ]
    for thread in threads:
        thread.start()
    return {"process": process, "threads": threads}


def stop_monitor(monitor: Monitor) -> int | None:
    """Close stdin, then escalate TERM and KILL on the process group."""
    process = monitor["process"]
    if process.stdin and not process.stdin.closed:
        process.stdin.close()
    for stop in (None, signal.SIGTERM, signal.SIGKILL):
        if process.poll() is not None:
            break
        if stop is not None:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, stop)
        with contextlib.suppress(subprocess.TimeoutExpired):
            process.wait(timeout=TERMINATE_WAIT_S)
    for thread in monitor["threads"]:
        thread.join(timeout=TERMINATE_WAIT_S)
    code: int | None = process.returncode
    return code


class Capture:
    """Own both UPDI monitors and retain the connection provenance of each line."""

    def __init__(
        self, proof: ProofRun, *, observe: Callable[[str, str], None] | None = None
    ) -> None:
        """Create a shared event stream without opening either adapter."""
        self.proof = proof
        self.observe = observe
        self.incoming: Incoming = queue.Queue()
        self.monitors: dict[str, Monitor] = {}
        self.ports = enrolled_ports()
        self.generations = dict.fromkeys(self.ports, 0)
        self.connections: dict[str, tuple[str, int]] = {}
        self.lines: list[str] = []
        self.line_segments: list[tuple[str, int, str]] = []
        self.records: list[dict[str, Any]] = []

    def record(self, role: str, stream: str, line: str, generation: int) -> None:
        """Journal host receipt time separately from embedded firmware time."""
        row = {
            "role": role,
            "stream": stream,
            "line": line,
            "connection": generation,
            "delivery": "after_reconnect" if generation > 1 else "initial_connection",
            "received_utc": datetime.now(UTC).isoformat(timespec="milliseconds"),
            "received_monotonic_ns": time.monotonic_ns(),
        }
        with (self.proof.run_dir / "events.jsonl").open("a") as out:
            out.write(json.dumps(row) + "\n")
        self.records.append(row)
        if stream == STDOUT and line.startswith(f"[{role.upper()}] "):
            if self.observe is not None:
                self.observe(role.upper(), line)
            self.lines.append(line)
            self.line_segments.append((role, generation, line))

    def connect(self, role: str, *, reset: bool = False) -> None:
        """Open a capture segment, optionally performing an authorized reset."""
        self.close(role)
        self.generations[role] += 1
        generation = self.generations[role]
        label = f"{role}-{generation}"
        self.connections[label] = (role, generation)
        self.monitors[role] = start_monitor(
            self.proof, label, self.ports[role], self.incoming, reset=reset
        )
        self.record(role, "capture_open", label, generation)

    def close(self, role: str) -> int | None:
        """Release a monitor while leaving already queued output attributable."""
        monitor = self.monitors.pop(role, None)
        if monitor is None:
            return None
        code = stop_monitor(monitor)
        self.drain_pending()
        self.record(role, "capture_close", str(code), self.generations[role])
        return code

    def disconnected(self, role: str) -> bool:
        """Return whether the active monitor can no longer take commands."""
        return role not in self.monitors or self.monitors[role]["process"].poll() is not None

    def send(self, role: str, command: str) -> int:
        """Queue one single-byte command exactly once; never replayed on disconnect."""
        self.drain_pending()
        if self.disconnected(role):
            msg = f"{role}: monitor disconnected before {command}"
            raise OSError(msg)
        process = self.monitors[role]["process"]
        if process.stdin.write(command.encode("ascii")) != 1:
            msg = f"{role}: command {command} was not fully queued"
            raise OSError(msg)
        process.stdin.flush()
        self.record(role, "host", command, self.generations[role])
        return len(self.lines)

    def drain_one(self, timeout: float) -> None:
        """Consume one event while retaining lines from previously closed segments."""
        try:
            label, stream, raw = self.incoming.get(timeout=timeout)
        except queue.Empty:
            return
        role, generation = self.connections[label]
        if raw is not None:
            self.record(role, stream, raw.decode("ascii", errors="replace").strip(), generation)

    def drain_pending(self) -> None:
        """Journal queued records before indexing a new command's response."""
        for _ in range(self.incoming.qsize()):
            self.drain_one(0)

    def fresh_lines(self, role: str, start: int) -> list[str]:
        """Return addressed output from the current monitor generation."""
        return [
            line
            for origin, generation, line in self.line_segments[start:]
            if origin == role and generation == self.generations[role]
        ]

    def wait(self, predicate: Callable[[], object], timeout: float) -> bool:
        """Wait for ``predicate``; fail at once when a monitor disconnects."""
        deadline = time.monotonic() + timeout
        while True:
            for role in self.monitors:
                if self.disconnected(role):
                    msg = f"{role}: monitor disconnected"
                    raise OSError(msg)
            if predicate():
                return True
            if time.monotonic() >= deadline:
                return False
            self.drain_one(0.1)
