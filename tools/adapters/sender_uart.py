"""One correlated Gateway connection over the existing UPDI terminal."""

import secrets
from collections import deque
from types import TracebackType
from typing import Self

from tools.adapters.capture import Capture, CaptureLimits, Launcher, upditerm_launcher
from tools.device_detection.firmware_events import CapturedLine, StreamKind

ROLE = "gateway"
PREFIX = "[GATEWAY] UART1 "
WAIT_SECONDS = 30.0
READY = "READY"
PENDING = "PENDING"


def mailbox_launcher(port: str, reset: bool) -> list[str]:
    """Return the upditerm argv that uses the Gateway's SRAM mailbox when it is present."""
    argv = upditerm_launcher(port, reset)
    argv.insert(argv.index(port), "-b")
    return argv


class GatewayUart:
    """Exchange bounded ASCII frames with one Gateway process."""

    def __init__(
        self, port: str, launcher: Launcher = mailbox_launcher, *, timeout: float = WAIT_SECONDS
    ) -> None:
        """Prepare a process connection without opening the port."""
        limits = CaptureLimits(line_limit=320)
        self._lines: deque[CapturedLine] = deque(maxlen=limits.queue_size)
        self._capture = Capture({ROLE: port}, self._offer, limits, launcher)
        self._run = ""
        self._timeout = timeout

    def _offer(self, line: CapturedLine) -> None:
        if line.stream is StreamKind.STDOUT and line.text.startswith(PREFIX):
            self._lines.append(line)

    def __enter__(self) -> Self:
        """Open a fresh terminal without resetting the Gateway."""
        self._capture.connect(ROLE)
        return self

    def __exit__(
        self,
        _typ: type[BaseException] | None,
        _exc: BaseException | None,
        _trace: TracebackType | None,
    ) -> None:
        """Release the Gateway adapter."""
        self._capture.close(ROLE)

    def write(self, command: str, *fields: str) -> None:
        """Send a command carrying the current run ID."""
        frame = " ".join((f"@{command}", self._run, *fields))
        try:
            self._capture.send(ROLE, f"{frame}\n")
        except OSError as exc:
            msg = f"Gateway UART write failed for {command}"
            raise OSError(msg) from exc

    def read(self) -> list[str]:
        """Return the next intact frame for this run or report a bounded failure."""
        out: list[str] = []

        def receive() -> bool:
            while self._lines:
                line = self._lines.popleft()
                run, _, message = line.text[len(PREFIX) :].partition(" ")
                if run != self._run:
                    continue
                if line.truncated or line.partial or line.decode_errors or not message:
                    msg = "invalid Gateway UART frame"
                    raise ValueError(msg)
                out.extend(message.split())
                return True
            return False

        if not self._capture.wait(receive, self._timeout):
            msg = "Gateway UART response timed out"
            raise TimeoutError(msg)
        return out

    def handshake(self, expected_serial: bytes) -> str:
        """Verify the responding AVR serial and return its current readiness."""
        self._run = f"{secrets.randbelow(0xFFFFFFFF) + 1:08X}"
        self.write("H")
        match self.read():
            case ["READY", serial, readiness]:
                if serial.upper() != expected_serial.hex().upper():
                    msg = "Gateway UART identity differs from enrollment"
                    raise PermissionError(msg)
                return readiness
            case _:
                msg = "Gateway did not answer the fresh UART handshake"
                raise ValueError(msg)
