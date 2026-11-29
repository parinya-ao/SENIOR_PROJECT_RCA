"""Append-only terminal rendering of FOTA events with receive-to-display latency."""

import time
from collections import deque
from collections.abc import Callable
from enum import IntEnum
from statistics import quantiles

from rich.console import Console

from tools.device_detection.evidence import DeviceRole
from tools.device_detection.firmware_events import CapturedLine, FotaEvent, FotaName, redact

NANOSECONDS = 1_000_000_000
LATENCY_WINDOW = 4096
P95_CUTS = 20
P95_INDEX = 18
UNAVAILABLE = "UNAVAILABLE"
DEBUG_LABEL = "DEBUG"
BUILD_PREFIX = 12
ROLE_LABEL = {DeviceRole.GATEWAY: "SENDER", DeviceRole.TRACKER: "RECEIVER"}


class Level(IntEnum):
    """How much of the stream is shown."""

    INFO = 0
    DEBUG = 1
    TRACE = 2


FAIL_NAMES = frozenset(
    {FotaName.FAILED, FotaName.INIT_FAILED, FotaName.BLOCKED, FotaName.GOLDEN_FAILED}
)
WARN_NAMES = frozenset({FotaName.UNKNOWN_ACTION, FotaName.MALFORMED})
DETAIL_NAMES = frozenset({FotaName.ACTION, FotaName.METRICS})


def _fields(event: FotaEvent) -> str:
    parts = []
    if event.session is not None:
        parts.append(f"session={event.session}")
    if event.build_id is not None:
        parts.append(f"build={event.build_id[:BUILD_PREFIX]}")
    if event.action is not None:
        parts.append(f"action={event.action} ticket={event.ticket:#06x} page={UNAVAILABLE}")
    if event.values:
        parts.append("values=" + ",".join(str(value) for value in event.values))
    return " ".join(parts)


def _level_of(event: FotaEvent) -> str:
    if event.name in FAIL_NAMES:
        return "FAIL"
    if event.name in WARN_NAMES:
        return "WARN"
    return DEBUG_LABEL if event.name in DETAIL_NAMES else "INFO"


class Renderer:
    """Print one flushed line per event; hide detail below the chosen verbosity."""

    def __init__(
        self,
        console: Console,
        verbosity: Level,
        scenario: str,
        clock: Callable[[], int] = time.monotonic_ns,
    ) -> None:
        """Start the elapsed clock now; ``scenario`` labels the run."""
        self.console = console
        self.verbosity = verbosity
        self.scenario = scenario
        self.clock = clock
        self.started = clock()
        self.latencies: deque[int] = deque(maxlen=LATENCY_WINDOW)

    def _print(self, level: str, component: str, message: str) -> None:
        elapsed = (self.clock() - self.started) / NANOSECONDS
        text = f"[{elapsed:06.3f}s] {level:<5} {component:<8} {redact(message)}".rstrip()
        self.console.print(text, markup=False, highlight=False, soft_wrap=True)

    def status(self, level: str, component: str, message: str) -> None:
        """Print an orchestrator check or phase line."""
        self._print(level, component, message)

    def event(self, event: FotaEvent) -> None:
        """Print a typed firmware event if its level is visible."""
        self.latencies.append(self.clock() - event.line.received_ns)
        level = _level_of(event)
        if level == DEBUG_LABEL and self.verbosity < Level.DEBUG:
            return
        label = event.name.value if event.name is not FotaName.ACTION else "ACTION"
        body = " ".join(part for part in (label, _fields(event)) if part)
        self._print(level, ROLE_LABEL[event.origin], body)

    def raw(self, line: CapturedLine) -> None:
        """Print a line that is not a firmware event, at TRACE only."""
        self.latencies.append(self.clock() - line.received_ns)
        if self.verbosity < Level.TRACE:
            return
        self._print("TRACE", ROLE_LABEL[line.role], f"{line.stream.value}: {line.text}")

    def p95_latency_ns(self) -> int | None:
        """Return the 95th percentile of receive-to-display latency, or None without samples."""
        if not self.latencies:
            return None
        if len(self.latencies) == 1:
            return self.latencies[0]
        return round(quantiles(self.latencies, n=P95_CUTS, method="inclusive")[P95_INDEX])
