"""Summarize observed FOTA timing and independently captured LED edges."""

import csv
import re
from collections.abc import Iterable
from itertools import pairwise
from pathlib import Path
from typing import Any

from tools.device_detection.evidence import DeviceRole
from tools.device_detection.firmware_events import CapturedLine, StreamKind

POLL_SAMPLE = re.compile(r"\[RECEIVER\] FOTA_METRICS ([\dA-F]{8}) ([\dA-F]{8}) ([\dA-F]{4})")
ROUND_SEND = re.compile(r"\[S\] 03 [\dA-F]{4}")
INSTALL = "[GATEWAY] FOTA_INSTALL_REQUEST"
MILLISECONDS_NS = 1_000_000
IDLE_TOLERANCE_PERCENT = 5
CAMPAIGN_PHASES = ("idle", "update")


def radio_observations(
    records: Iterable[CapturedLine], first_ready: str, fragments: int
) -> dict[str, Any]:
    """Extract observed overhead, send count and install-to-ready latency."""
    samples: list[tuple[int, ...]] = []
    send_count = 0
    install_ns = None
    ready_ns = None
    for row in records:
        if row.stream is not StreamKind.STDOUT:
            continue
        line = row.text
        match = POLL_SAMPLE.fullmatch(line)
        if row.role is DeviceRole.TRACKER and match:
            samples.append(tuple(int(field, 16) for field in match.groups()))
        if row.role is DeviceRole.GATEWAY:
            send_count += int(ROUND_SEND.fullmatch(line) is not None)
            if line == INSTALL and install_ns is None:
                install_ns = row.received_ns
        elif line == first_ready and ready_ns is None:
            ready_ns = row.received_ns
    return {
        "tracker_poll_max_us": max((sample[0] for sample in samples), default=None),
        "tracker_log_max_us": max((sample[1] for sample in samples), default=None),
        "tracker_log_drops_observed": max((sample[2] for sample in samples), default=None),
        "data_send_actions_observed": send_count,
        "excess_send_actions_observed": max(send_count - fragments, 0) if send_count else None,
        "install_request_to_ready_ms": (
            (ready_ns - install_ns) / MILLISECONDS_NS
            if ready_ns is not None and install_ns is not None and ready_ns >= install_ns
            else None
        ),
    }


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
