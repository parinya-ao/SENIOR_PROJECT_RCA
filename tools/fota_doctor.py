"""Doctor: passive bench checks plus an approved read-only identity, layout and firmware probe."""

import shutil
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from enum import StrEnum

from tools.adapters.avrdude import AVRDUDE, Identity, Snapshot, read_snapshot
from tools.adapters.commands import Emit
from tools.contract.schema import Contract
from tools.device_detection.evidence import DeviceRole
from tools.device_detection.hardware_registry import EnrolledDevice
from tools.fota_hil import active_version, authorize_session

PROGRAMMER_ROLE = {DeviceRole.GATEWAY: "gateway", DeviceRole.TRACKER: "receiver"}
LABEL = {DeviceRole.GATEWAY: "SENDER", DeviceRole.TRACKER: "RECEIVER"}
KIB = 1024
Reader = Callable[..., Snapshot]


class Verdict(StrEnum):
    """Doctor finding statuses."""

    PASSED = "PASS"
    FAIL = "FAIL"
    BLOCKED = "BLOCKED"
    UNAVAILABLE = "UNAVAILABLE"
    NOT_EXECUTED = "NOT_EXECUTED"


@dataclass(frozen=True)
class Check:
    """One doctor finding."""

    status: str
    name: str
    detail: str
    scope: str = ""


def layout_check(fuses: bytes, contract: Contract) -> Check:
    """Compare the Receiver BOOTSIZE and CODESIZE readback with the contract."""
    offsets = contract.fuses
    actual = (fuses[offsets.bootsize_offset], fuses[offsets.codesize_offset])
    expected = (contract.receiver.bootsize_fuse, contract.receiver.codesize_fuse)
    if actual == expected:
        return Check("PASS", "FUSE", f"BOOTSIZE={actual[0]:#04x} CODESIZE={actual[1]:#04x}")
    detail = (
        f"expected BOOTSIZE={expected[0]:#04x} CODESIZE={expected[1]:#04x}, "
        f"actual BOOTSIZE={actual[0]:#04x} CODESIZE={actual[1]:#04x}; "
        "repair is only through the approved provisioning path"
    )
    return Check("BLOCKED", "FUSE", detail)


def probe_plan(registry: Mapping[DeviceRole, EnrolledDevice]) -> dict[str, object]:
    """Describe the read-only probe an approval covers."""
    return {
        "serials": {role.value: entry.serial_number.hex() for role, entry in registry.items()},
        "operations": [
            "UPDI programming-mode entry and reset per board",
            "read signature, serial, flash, EEPROM, fuses and lock",
        ],
        "writes": [],
    }


def identity_plan(
    registry: Mapping[DeviceRole, EnrolledDevice], role: DeviceRole
) -> dict[str, object]:
    """Describe the one-board identity read an approval covers."""
    return {
        "role": role.value,
        "operations": [
            "UPDI programming-mode entry and reset of one board",
            "read signature, serial, fuses and lock",
        ],
        "writes": [],
    }


def identity_checks(identity: Identity, enrolled: EnrolledDevice) -> list[Check]:
    """Print the live identity and compare it with the enrollment without trusting either."""
    checks = [
        Check(
            "PASS",
            "IDENTITY",
            f"serial {identity.sernum.hex()} signature {identity.signature.hex()} "
            f"fuses {identity.fuses.hex()} lock {identity.lock.hex()}",
        )
    ]
    if identity.sernum != enrolled.serial_number:
        checks.append(
            Check(
                "BLOCKED", "ENROLL", f"serial differs from enrolled {enrolled.serial_number.hex()}"
            )
        )
    else:
        checks.append(Check("PASS", "ENROLL", "serial matches enrollment"))
    if identity.fuses != enrolled.fuses:
        checks.append(
            Check("BLOCKED", "ENROLL", f"fuses differ from enrolled {enrolled.fuses.hex()}")
        )
    else:
        checks.append(Check("PASS", "ENROLL", "fuses match enrollment"))
    return checks


def adapter_checks(
    registry: Mapping[DeviceRole, EnrolledDevice],
    ports: Mapping[DeviceRole, str],
    accessible: Callable[[str], bool],
    unowned: Callable[[str], bool],
    unusable: Mapping[str, str] | None = None,
) -> list[Check]:
    """Block when an enrolled board is not attached on a readable, writable and free adapter."""
    causes = "".join(f"; {port}: {why}" for port, why in sorted((unusable or {}).items()))
    checks = []
    for role in registry:
        if role not in ports:
            detail = f"enrolled board {registry[role].serial_number.hex()} not found by AVR serial"
            detail += causes or "; no adapter attached"
            checks.append(Check("BLOCKED", LABEL[role], detail))
        elif not accessible(ports[role]):
            checks.append(Check("BLOCKED", LABEL[role], "adapter not readable/writable"))
        elif not unowned(ports[role]):
            checks.append(Check("BLOCKED", LABEL[role], "adapter is held by another process"))
        else:
            checks.append(Check("PASS", LABEL[role], f"adapter {ports[role]} accessible"))
    return checks


def _role_checks(
    snapshot: Snapshot,
    role: DeviceRole,
    contract: Contract,
    images: Mapping[int, bytes],
) -> list[Check]:
    flash = Check("PASS", "FLASH", f"{len(snapshot.flash)} bytes")
    identity = Check(
        "PASS", LABEL[role], f"serial {snapshot.sernum.hex()} signature {snapshot.signature.hex()}"
    )
    if role is not DeviceRole.TRACKER:
        return [identity, flash, Check("PASS", "FUSE", "matches enrollment")]
    boot = contract.receiver.boot_region
    boot_kib = (boot.size if boot else 0) // KIB
    layout = f"Boot={boot_kib}KiB App={contract.receiver.app_region.size // KIB}KiB"
    version = active_version(snapshot.flash, images, contract.receiver.app_region.start)
    firmware = (
        Check("PASS", "IMAGE", f"active application version {version}")
        if version is not None
        else Check("UNAVAILABLE", "IMAGE", "readback matches no approved application image")
    )
    return [
        identity,
        Check("PASS", "FLASH", f"{len(snapshot.flash)} bytes {layout}"),
        layout_check(snapshot.fuses, contract),
        firmware,
    ]


@dataclass(frozen=True)
class Bench:
    """Everything a probe compares a board against."""

    registry: Mapping[DeviceRole, EnrolledDevice]
    contract: Contract
    images: Mapping[int, bytes]


def probe(
    emit: Emit,
    bench: Bench,
    approval: str | None,
    reader: Reader = read_snapshot,
) -> list[Check]:
    """Read each enrolled board once after the exact approval digest is presented."""
    serials = {role.value: entry.serial_number.hex() for role, entry in bench.registry.items()}
    authorize_session(approval, probe_plan(bench.registry), serials)
    return read_bench(emit, bench, reader)


def read_bench(emit: Emit, bench: Bench, reader: Reader = read_snapshot) -> list[Check]:
    """Read each enrolled board once; the caller has already obtained approval."""
    checks: list[Check] = []
    for role, entry in bench.registry.items():
        key = PROGRAMMER_ROLE[role]
        try:
            snapshot = reader(emit, key, expected_fuses=entry.fuses, label=f"doctor-{key}")
        except (OSError, ValueError) as exc:
            checks.append(Check("BLOCKED", LABEL[role], str(exc), LABEL[role]))
            continue
        checks.extend(
            replace(item, scope=LABEL[role])
            for item in _role_checks(snapshot, role, bench.contract, bench.images)
        )
    return checks


def tool_checks(which: Callable[[str], str | None] = shutil.which) -> list[Check]:
    """Report the executables every hardware step needs."""
    found = {
        "avrdude": str(AVRDUDE) if AVRDUDE.exists() else None,
        "uv": which("uv"),
        "fuser": which("fuser"),
    }
    return [
        Check("PASS", "TOOL", f"{name} {path}")
        if path
        else Check("BLOCKED", "TOOL", f"{name} not found")
        for name, path in found.items()
    ]


def exit_code(checks: list[Check]) -> int:
    """Return 1 for any failure, 2 for any block, else 0."""
    statuses = {check.status for check in checks}
    if Verdict.FAIL in statuses:
        return 1
    return 2 if Verdict.BLOCKED in statuses else 0
