"""Stream FOTA metrics from observed events and summarize independently captured LED edges."""

import csv
from dataclasses import dataclass, field
from itertools import pairwise
from pathlib import Path
from typing import Any

from tools.device_detection.evidence import DeviceRole
from tools.device_detection.firmware_events import FotaEvent, FotaName

UNAVAILABLE = "UNAVAILABLE"
MILLISECONDS_NS = 1_000_000
IDLE_TOLERANCE_PERCENT = 5
CAMPAIGN_PHASES = ("idle", "update")
INSTALL_MARK = "install"
PARSER_ERRORS = frozenset({FotaName.UNKNOWN_ACTION, FotaName.MALFORMED})


def _gap(marks: dict[str, int], first: str, second: str) -> int | None:
    if first in marks and second in marks and marks[second] >= marks[first]:
        return marks[second] - marks[first]
    return None


@dataclass(frozen=True)
class MetricsReport:
    """Observed metrics; ``None`` means the instrumentation did not produce the value."""

    transfer_ns: int | None
    install_ns: int | None
    send_rounds: int | None
    retransmissions: int | None
    page_nacks: int | None
    page_timeouts: int | None
    retry_exhausted: int | None
    software_resets: int | None
    parser_errors: int
    poll_max_us: int | None
    log_max_us: int | None
    log_drops: int | None

    def render(self) -> dict[str, str]:
        """Return every metric as text, with UNAVAILABLE for unobserved values."""
        return {
            name: UNAVAILABLE if value is None else str(value)
            for name, value in self.__dict__.items()
        }


@dataclass
class StreamingMetrics:
    """Accumulate counters and host arrival marks without keeping any raw event."""

    marks: dict[str, int] = field(default_factory=dict)
    actions: dict[str, int] = field(default_factory=dict)
    seen: set[DeviceRole] = field(default_factory=set)
    parser_errors: int = 0
    polls: list[tuple[int, ...]] = field(default_factory=list)

    def _mark(self, event: FotaEvent) -> None:
        arrived = event.line.received_ns
        if event.name is FotaName.START:
            self.marks.setdefault("start", arrived)
        elif event.name is FotaName.INSTALL_REQUEST:
            self.marks.setdefault(INSTALL_MARK, arrived)
        elif (
            event.name is FotaName.READY
            and event.origin is DeviceRole.TRACKER
            and INSTALL_MARK in self.marks
        ):
            self.marks.setdefault("ready", arrived)

    def observe(self, event: FotaEvent) -> None:
        """Fold one event into the counters."""
        if event.name in PARSER_ERRORS:
            self.parser_errors += 1
        elif event.name is FotaName.ACTION and event.action is not None:
            self.seen.add(event.origin)
            self.actions[event.action] = self.actions.get(event.action, 0) + 1
        elif event.name is FotaName.METRICS:
            self.polls.append(event.values)
        else:
            self._mark(event)

    def _count(self, action: str, origin: DeviceRole) -> int | None:
        return self.actions.get(action, 0) if origin in self.seen else None

    def snapshot(self, fragments: int) -> MetricsReport:
        """Return the report for a campaign that expected ``fragments`` data rounds."""
        rounds = self._count("kSendRound", DeviceRole.GATEWAY)
        resets = [
            self._count(name, DeviceRole.TRACKER) for name in ("kSoftwareReset", "kWatchdogReset")
        ]
        return MetricsReport(
            _gap(self.marks, "start", INSTALL_MARK),
            _gap(self.marks, INSTALL_MARK, "ready"),
            rounds,
            None if rounds is None else max(rounds - fragments, 0),
            self._count("kPageNack", DeviceRole.TRACKER),
            self._count("kPageTimeout", DeviceRole.TRACKER),
            self._count("kRetryExhausted", DeviceRole.GATEWAY),
            None if None in resets else sum(count or 0 for count in resets),
            self.parser_errors,
            max((poll[0] for poll in self.polls), default=None),
            max((poll[1] for poll in self.polls), default=None),
            max((poll[2] for poll in self.polls), default=None),
        )


def led_observations(path: Path, version: int, interval_ms: int) -> dict[str, Any]:
    """Evaluate independent sensor edges for one installed LED profile."""
    phases: dict[str, list[int]] = {name: [] for name in CAMPAIGN_PHASES}
    with path.open(newline="") as stream:
        for record in csv.DictReader(stream):
            if int(record["version"]) == version:
                phases[record["phase"]].append(int(record["edge_ns"]))
    result: dict[str, Any] = {}
    for phase, edges in phases.items():
        periods = [(after - before) / MILLISECONDS_NS for before, after in pairwise(edges)]
        if any(period <= 0 for period in periods):
            msg = "independent LED sensor timestamps must strictly increase within each phase"
            raise ValueError(msg)
        if not periods:
            result[phase] = {"status": "NOT_MEASURED", "edges": len(edges)}
            continue
        deviation = max(abs(value - interval_ms) for value in periods)
        result[phase] = {
            "status": "MEASURED",
            "edges": len(edges),
            "min_ms": min(periods),
            "max_ms": max(periods),
            "max_deviation_ms": deviation,
        }
        if phase == CAMPAIGN_PHASES[0]:
            result[phase]["status"] = (
                "PASS" if 100 * deviation <= interval_ms * IDLE_TOLERANCE_PERCENT else "FAIL"
            )
    return result
