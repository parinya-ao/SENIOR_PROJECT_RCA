"""Find enrolled boards on live USB serial adapters by their AVR serial number alone."""

import re
from collections.abc import Callable, Mapping
from functools import cache
from pathlib import Path

from tools.adapters.capture import BAUD
from tools.adapters.commands import (
    FUSER_UNUSED,
    TIMEOUT_CODE,
    Command,
    Emit,
    port_unowned,
    run_command,
)
from tools.device_detection.board_identity import BoardAssignment, assign_roles, require
from tools.device_detection.evidence import DeviceRole
from tools.device_detection.hardware_registry import EnrolledDevice, load_hardware_registry

BY_PATH = Path("/dev/serial/by-path")
PROBE_SECONDS = 20.0
PROBE_ATTEMPTS = 3
LEGACY_ROLES = {"gateway": DeviceRole.GATEWAY, "receiver": DeviceRole.TRACKER}
_SERIAL = re.compile(r"[0-9a-fA-F]{32}")


def parse_serial(text: str) -> bytes | None:
    """Accept exactly one 32-digit hex line; anything else is a failed read."""
    line = text.strip()
    return bytes.fromhex(line) if _SERIAL.fullmatch(line) else None


NO_ECHO = "no UPDI echo: adapter TX does not reach RX (check the UPDI wire/resistor, re-seat it)"
SILENT = "target silent: adapter echoes but the MCU does not answer (unpowered, UPDI pin open)"
CANNOT_OPEN = "cannot open port"
TIMED_OUT = f"probe timed out after {PROBE_SECONDS:.0f}s"
# A wiring or permission fault does not heal between attempts; retrying only delays the report.
DETERMINISTIC = (NO_ECHO, CANNOT_OPEN)
HELD = "held by another process: not opened for identity"


# upditerm's own messages (third_party/upditerm/upditerm.py); zero bytes back means silence.
_CAUSES = (
    (("Cannot open serial port",), CANNOT_OPEN),
    (("echo mismatch", "actual_len=0"), NO_ECHO),
    (("response mismatch", "actual_len=0"), SILENT),
)


def classify_probe(code: int, text: str) -> bytes | str:
    """Return the serial from a clean probe, otherwise the reason it could not be read."""
    if code == TIMEOUT_CODE:
        return TIMED_OUT
    if code == 0 and (serial := parse_serial(text)) is not None:
        return serial
    lines = [line for line in text.strip().splitlines() if line.strip()]
    last = lines[-1].strip() if lines else "no output"
    for markers, reason in _CAUSES:
        if all(marker in text for marker in markers):
            return f"{reason}: {last}" if reason == CANNOT_OPEN else reason
    return f"unreadable: {last}"


def _probe_serial(port: str) -> bytes | str:
    """Read SIGROW.SERNUM through UPDI without a reset or a programming session."""
    argv = ["uv", "run", "--no-project", "python", "-u", "third_party/upditerm/upditerm.py"]
    result = run_command(
        Command("serial", [*argv, "-s", port, BAUD], PROBE_SECONDS), lambda *_: None
    )
    return classify_probe(result.code, (result.stdout + result.stderr).decode(errors="replace"))


Probe = Callable[[str], bytes | str | None]


def retrying(probe: Probe, *, attempts: int = PROBE_ATTEMPTS) -> Probe:
    """Retry a transient failure: the UPDI link may need a re-sync after an earlier session."""

    def attempt(port: str) -> bytes | str | None:
        result: bytes | str | None = None
        for _ in range(attempts):
            result = probe(port)
            if isinstance(result, bytes) or (
                isinstance(result, str) and result.startswith(DETERMINISTIC)
            ):
                break
        return result

    return attempt


def _ttys(by_path: Path) -> list[str]:
    """Resolve by-path aliases to distinct tty device paths."""
    if not by_path.is_dir():
        return []
    return sorted({str(link.resolve()) for link in by_path.iterdir()})


def discover(
    registry: Mapping[DeviceRole, EnrolledDevice],
    *,
    by_path: Path = BY_PATH,
    probe: Probe | None = None,
    owned: Callable[[str], bool] = lambda port: not port_unowned(port),
) -> BoardAssignment:
    """Probe every unowned adapter once and assign roles by enrolled serial."""
    read = probe if probe is not None else retrying(_probe_serial)
    observed = {port: HELD if owned(port) else read(port) for port in _ttys(by_path)}
    return assign_roles(observed, {role: item.serial_number for role, item in registry.items()})


@cache
def live() -> BoardAssignment:
    """Discover the attached boards once per process."""
    return discover(load_hardware_registry())


def port_for(role: DeviceRole) -> str:
    """Return the live port of one enrolled board or raise OSError."""
    return require(live(), role)


def enrolled_ports() -> Mapping[str, str]:
    """Return the live port of every attached enrolled board, keyed by build-role label."""
    ports = live().ports
    return {name: ports[role] for name, role in LEGACY_ROLES.items() if role in ports}


def check_port_owners(emit: Emit) -> list[str]:
    """Return attached roles whose port another process has taken since discovery."""
    held = []
    for role, port in enrolled_ports().items():
        result = run_command(Command(f"owners-{role}", ["fuser", port], 10.0), emit)
        if result.code != FUSER_UNUSED:
            held.append(role)
    return held


__all__ = [
    "check_port_owners",
    "classify_probe",
    "discover",
    "enrolled_ports",
    "live",
    "parse_serial",
    "port_for",
]
