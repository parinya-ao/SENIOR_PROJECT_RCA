"""Bounded real-time capture of both boards through the UPDI terminal, kept in memory only."""

import contextlib
import os
import queue
import select
import signal
import subprocess
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from typing import IO

from tools.adapters.commands import ROOT
from tools.device_detection.evidence import DeviceRole
from tools.device_detection.firmware_events import CapturedLine, StreamKind, frame_lines

BAUD = "38400"
READ_BYTES = 4096
PUT_TIMEOUT = 1.0
WRITE_SECONDS = 1.0
PUMP_SECONDS = 0.1
TERMINATE_WAIT_S = 2.0
Launcher = Callable[[str, bool], list[str]]
Sink = Callable[[CapturedLine], None]
RawSink = Callable[[str, StreamKind, bytes], None]


@dataclass(frozen=True)
class CaptureLimits:
    """Memory bounds: queued items, bytes per line and retained diagnostic lines."""

    queue_size: int = 4096
    line_limit: int = 256
    history: int = 4096


@dataclass(frozen=True)
class CaptureIntegrity:
    """Whether the evidence of one role is complete."""

    overflowed: bool
    drops: int
    partial_lines: int
    decode_errors: int
    exited: bool


@dataclass
class _Stats:
    drops: int = 0
    partial_lines: int = 0
    decode_errors: int = 0


@dataclass(frozen=True)
class _Item:
    role: str
    generation: int
    stream: StreamKind
    data: bytes
    received_ns: int
    truncated: bool
    partial: bool


@dataclass
class _Monitor:
    role: str
    generation: int
    process: subprocess.Popen[bytes]
    readers: list[threading.Thread] = field(default_factory=list)


def upditerm_launcher(port: str, reset: bool) -> list[str]:
    """Return the argv of the repository's UPDI serial terminal."""
    return [
        "uv", "run", "--no-project", "python", "-u", "third_party/upditerm/upditerm.py",
        *(["-r"] if reset else []), port, BAUD,
    ]  # fmt: skip


def _spawn(argv: list[str]) -> subprocess.Popen[bytes]:
    return subprocess.Popen(  # noqa: S603 -- fixed argv, no shell
        argv,
        cwd=ROOT,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        bufsize=0,
        start_new_session=True,
        env={**os.environ, "PYTHONUNBUFFERED": "1"},
    )


def _stop(monitor: _Monitor) -> int | None:
    process = monitor.process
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
    for reader in monitor.readers:
        reader.join(timeout=TERMINATE_WAIT_S)
    return process.returncode


class Capture:
    """Own both UPDI monitors; every line is framed, bounded and stamped with its generation."""

    def __init__(
        self,
        ports: Mapping[str, str],
        sink: Sink,
        limits: CaptureLimits | None = None,
        launcher: Launcher = upditerm_launcher,
        *,
        raw_sink: RawSink | None = None,
    ) -> None:
        """Prepare capture for ``ports`` without opening any adapter."""
        self.ports = dict(ports)
        self.sink = sink
        self.limits = limits or CaptureLimits()
        self.launcher = launcher
        self.raw_sink = raw_sink
        self.incoming: queue.Queue[_Item] = queue.Queue(maxsize=self.limits.queue_size)
        self.monitors: dict[str, _Monitor] = {}
        self.generations = dict.fromkeys(self.ports, 0)
        self.history: deque[CapturedLine] = deque(maxlen=self.limits.history)
        self.sequence = 0
        self.evicted_through = 0
        self._roles = {role: self._canonical(role) for role in self.ports}
        self._stats = {role: _Stats() for role in self.ports}
        self._lock = threading.Lock()

    @staticmethod
    def _canonical(role: str) -> DeviceRole:
        canonical = DeviceRole.from_legacy(role)
        if canonical is None:
            msg = f"unknown capture role {role}"
            raise ValueError(msg)
        return canonical

    def _record(self, line: CapturedLine) -> None:
        if len(self.history) == self.history.maxlen:
            self.evicted_through = self.history[0].sequence
        self.sequence += 1
        stamped = replace(line, sequence=self.sequence)
        self.history.append(stamped)
        self.sink(stamped)

    def _publish(self, role: str, generation: int, stream: StreamKind, text: str) -> None:
        self._record(
            CapturedLine(self._roles[role], generation, 0, time.monotonic_ns(), stream, text)
        )

    def _deliver(self, item: _Item) -> None:
        text = item.data.decode("utf-8", errors="replace")
        errors = text.count("\ufffd") - item.data.decode("utf-8", errors="ignore").count("\ufffd")
        stats = self._stats[item.role]
        stats.decode_errors += errors
        stats.partial_lines += int(item.partial)
        self._record(
            CapturedLine(
                self._roles[item.role],
                item.generation,
                0,
                item.received_ns,
                item.stream,
                text,
                item.truncated,
                item.partial,
                errors,
            )
        )

    def _offer(
        self,
        monitor: _Monitor,
        stream: StreamKind,
        data: bytes,
        *,
        truncated: bool = False,
        partial: bool = False,
    ) -> None:
        item = _Item(
            monitor.role, monitor.generation, stream, data, time.monotonic_ns(), truncated, partial
        )
        try:
            self.incoming.put(item, timeout=PUT_TIMEOUT)
        except queue.Full:
            with self._lock:
                self._stats[monitor.role].drops += 1

    def _read(self, monitor: _Monitor, stream: StreamKind, source: IO[bytes]) -> None:
        buffer = b""
        limit = self.limits.line_limit
        try:
            while chunk := os.read(source.fileno(), READ_BYTES):
                if self.raw_sink is not None:
                    self.raw_sink(monitor.role, stream, chunk)
                lines, buffer = frame_lines(buffer, chunk, limit)
                for raw, truncated in lines:
                    self._offer(monitor, stream, raw, truncated=truncated)
        except OSError, ValueError:
            with self._lock:
                self._stats[monitor.role].drops += 1
        if buffer:
            self._offer(monitor, stream, buffer, partial=True, truncated=len(buffer) > limit)

    def connect(self, role: str, *, reset: bool = False) -> None:
        """Open a new capture generation, optionally performing an authorized reset."""
        self.close(role)
        self.generations[role] += 1
        generation = self.generations[role]
        process = _spawn(self.launcher(self.ports[role], reset))
        monitor = _Monitor(role, generation, process)
        for stream, source in (
            (StreamKind.STDOUT, process.stdout),
            (StreamKind.STDERR, process.stderr),
        ):
            if source is not None:
                reader = threading.Thread(
                    target=self._read, args=(monitor, stream, source), daemon=True
                )
                monitor.readers.append(reader)
                reader.start()
        self.monitors[role] = monitor
        self._publish(role, generation, StreamKind.LIFECYCLE, f"capture_open {role}-{generation}")

    def close(self, role: str) -> int | None:
        """Release a monitor, keeping already queued output attributable."""
        monitor = self.monitors.pop(role, None)
        if monitor is None:
            return None
        code = _stop(monitor)
        self.pump(0)
        self._publish(role, monitor.generation, StreamKind.LIFECYCLE, f"capture_close {code}")
        return code

    def disconnected(self, role: str) -> bool:
        """Return whether the active monitor can no longer take commands."""
        return role not in self.monitors or self.monitors[role].process.poll() is not None

    def integrity(self, role: str) -> CaptureIntegrity:
        """Report whether every line of ``role`` was captured."""
        stats = self._stats[role]
        return CaptureIntegrity(
            stats.drops > 0,
            stats.drops,
            stats.partial_lines,
            stats.decode_errors,
            self.disconnected(role),
        )

    def pump(self, timeout: float) -> int:
        """Deliver queued lines to the sink; wait up to ``timeout`` for the first one."""
        delivered = 0
        while True:
            try:
                item = (
                    self.incoming.get(timeout=timeout)
                    if timeout > 0 and delivered == 0
                    else self.incoming.get_nowait()
                )
            except queue.Empty:
                return delivered
            self._deliver(item)
            delivered += 1

    def send(self, role: str, command: str) -> int:
        """Write one ASCII command or bounded payload exactly once."""
        data = command.encode("ascii")
        if not 0 < len(data) <= select.PIPE_BUF:
            msg = "command must fit in one atomic pipe write"
            raise ValueError(msg)
        self.pump(0)
        if self.disconnected(role):
            msg = f"{role}: monitor disconnected before {command}"
            raise OSError(msg)
        monitor = self.monitors[role]
        stdin = monitor.process.stdin
        if stdin is None or not select.select([], [stdin.fileno()], [], WRITE_SECONDS)[1]:
            msg = f"{role}: command {command} was not accepted within {WRITE_SECONDS}s"
            raise OSError(msg)
        if os.write(stdin.fileno(), data) != len(data):
            msg = f"{role}: command {command} was not fully queued"
            raise OSError(msg)
        before = self.sequence
        self._publish(role, monitor.generation, StreamKind.HOST, command)
        return before

    def fresh_lines(self, role: str, since: int) -> list[str]:
        """Return addressed stdout lines of the current connection that followed ``since``."""
        if since < self.evicted_through:
            msg = f"{role}: capture history no longer holds the requested lines"
            raise OSError(msg)
        prefix = f"[{role.upper()}] "
        return [
            line.text
            for line in self.history
            if line.sequence > since
            and line.stream is StreamKind.STDOUT
            and line.role is self._roles[role]
            and line.generation == self.generations[role]
            and line.text.startswith(prefix)
        ]

    def _require_intact(self) -> None:
        for role in self.ports:
            if self._stats[role].drops:
                msg = f"{role}: capture overflow; evidence incomplete"
                raise OSError(msg)

    def _settle(self, role: str) -> None:
        for reader in self.monitors[role].readers:
            reader.join(timeout=TERMINATE_WAIT_S)
        self.pump(0)

    def wait(self, predicate: Callable[[], object], timeout: float) -> bool:
        """Wait for ``predicate``; fail at once on overflow or when a monitor exits unmet."""
        deadline = time.monotonic() + timeout
        while True:
            self._require_intact()
            if predicate():
                return True
            for role in list(self.monitors):
                if self.disconnected(role):
                    self._settle(role)
                    self._require_intact()
                    if predicate():
                        return True
                    msg = f"{role}: monitor disconnected"
                    raise OSError(msg)
            if time.monotonic() >= deadline:
                return False
            self.pump(PUMP_SECONDS)
