"""Find enrolled boards on live USB serial adapters by their AVR serial number alone."""

import re
from collections.abc import Callable, Mapping
from functools import cache
from pathlib import Path

from tools.adapters.capture import BAUD
from tools.adapters.commands import (
    FUSER_UNUSED,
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


def _probe_serial(port: str) -> bytes | None:
    """Read SIGROW.SERNUM through UPDI without a reset or a programming session."""
    argv = ["uv", "run", "--no-project", "python", "-u", "third_party/upditerm/upditerm.py"]
    result = run_command(
        Command("serial", [*argv, "-s", port, BAUD], PROBE_SECONDS), lambda *_: None
    )
    return parse_serial(result.stdout.decode(errors="replace")) if result.code == 0 else None


def retrying(
    probe: Callable[[str], bytes | None], *, attempts: int = PROBE_ATTEMPTS
) -> Callable[[str], bytes | None]:
    """Retry an unreadable port: the UPDI link may need a re-sync after an earlier session."""

    def attempt(port: str) -> bytes | None:
        for _ in range(attempts):
            serial = probe(port)
            if serial is not None:
                return serial
        return None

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
    probe: Callable[[str], bytes | None] | None = None,
    owned: Callable[[str], bool] = lambda port: not port_unowned(port),
) -> BoardAssignment:
    """Probe every unowned adapter once and assign roles by enrolled serial."""
    read = probe if probe is not None else retrying(_probe_serial)
    observed = {port: None if owned(port) else read(port) for port in _ttys(by_path)}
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
    "discover",
    "enrolled_ports",
    "live",
    "parse_serial",
    "port_for",
]
