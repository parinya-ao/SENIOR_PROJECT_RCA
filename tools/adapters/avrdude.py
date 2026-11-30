"""Protected-memory snapshots through avrdude; reads stream over stdout and never write."""

from dataclasses import dataclass
from pathlib import Path

from tools.adapters.board_discovery import port_for
from tools.adapters.commands import ROOT, Command, CommandResult, Emit, run_command
from tools.device_detection.evidence import DeviceRole
from tools.device_detection.hardware_registry import load_hardware_registry

AVRDUDE = Path.home() / ".platformio/packages/tool-avrdude/avrdude"
AVRDUDE_CONF = AVRDUDE.with_name("avrdude.conf")
ENROLLMENT = ROOT / "hardware/enrollment.toml"
BAUD = 115_200
FALLBACK_BAUD = 57_600
SNAPSHOT_SECONDS = 60.0
FLASH_SIZE = 131072
EEPROM_SIZE = 512
FUSE_SIZE = 16
SERNUM_SIZE = 16
SIGNATURE_SIZE = 3
LOCK_SIZE = 4
USERSIG_SIZE = 32
SIGNATURE = bytes.fromhex("1e970a")
UNLOCKED = bytes.fromhex("5cc5c55c")
MISMATCH_MARKER = "verification mismatch"


@dataclass(frozen=True)
class Snapshot:
    """Protected memories of one target, in the order avrdude emits them."""

    signature: bytes
    sernum: bytes
    flash: bytes
    eeprom: bytes
    fuses: bytes
    lock: bytes
    usersig: bytes = b""


@dataclass(frozen=True)
class Identity:
    """Signature, serial number, fuses and lock bits of one target; no Flash."""

    signature: bytes
    sernum: bytes
    fuses: bytes
    lock: bytes


IDENTITY_MEMORIES = ("signature", "sernum", "fuses", "lock")

SIZES = {
    "signature": SIGNATURE_SIZE,
    "sernum": SERNUM_SIZE,
    "flash": FLASH_SIZE,
    "eeprom": EEPROM_SIZE,
    "fuses": FUSE_SIZE,
    "lock": LOCK_SIZE,
}


def _live_port(role: str) -> str:
    canonical = DeviceRole.from_legacy(role)
    if canonical is None:
        msg = "unknown programming target"
        raise ValueError(msg)
    return port_for(canonical)


def programmer_args(role: str, baud: int = BAUD, *, port: str | None = None) -> list[str]:
    """Return the page-scoped serialupdi programmer prefix for an enrolled role."""
    return [
        str(AVRDUDE), "-N", "-C", str(AVRDUDE_CONF), "-p", "avr128da28", "-c", "serialupdi",
        "-P", port if port is not None else _live_port(role), "-b", str(baud), "-D",
    ]  # fmt: skip


def enrolled_fuses(role: str) -> bytes:
    """Return the fuse bytes recorded at enrollment; never proof of the live device."""
    canonical = DeviceRole.from_legacy(role)
    if canonical is None:
        msg = "unknown programming target"
        raise ValueError(msg)
    return load_hardware_registry(ENROLLMENT)[canonical].fuses


def failed(result: CommandResult) -> bool:
    """Treat a nonzero exit or any verification mismatch as failure; sernum only warns."""
    return result.code != 0 or MISMATCH_MARKER in result.stderr.decode(errors="replace")


def _immediate(data: bytes) -> str:
    return ",".join(f"{byte:#04x}" for byte in data)


def same_target_args(snapshot: Snapshot) -> list[str]:
    """Verify serial number and fuses against ``snapshot`` inside the writing command."""
    return [
        item
        for memory in ("sernum", "fuses")
        for item in ("-U", f"{memory}:v:{_immediate(getattr(snapshot, memory))}:m")
    ]


def _read(label: str, role: str, emit: Emit) -> CommandResult:
    reads = [item for memory in SIZES for item in ("-U", f"{memory}:r:-:r")]
    result = CommandResult(label, 1, b"", b"")
    for baud in (BAUD, FALLBACK_BAUD):
        argv = [*programmer_args(role, baud), *reads]
        result = run_command(Command(label, argv, SNAPSHOT_SECONDS, binary_stdout=True), emit)
        if not failed(result) and len(result.stdout) == sum(SIZES.values()):
            return result
    return result


def _split(data: bytes) -> Snapshot:
    parts: dict[str, bytes] = {}
    offset = 0
    for name, size in SIZES.items():
        parts[name] = data[offset : offset + size]
        offset += size
    return Snapshot(**parts)


def read_memories(
    emit: Emit, role: str, names: tuple[str, ...], label: str, *, port: str | None = None
) -> dict[str, bytes]:
    """Read the named memories of whatever board sits on ``role``'s adapter; never writes."""
    sizes = SIZES | {"usersig": USERSIG_SIZE}
    reads = [item for memory in names for item in ("-U", f"{memory}:r:-:r")]
    expected = sum(sizes[memory] for memory in names)
    result = CommandResult(label, 1, b"", b"")
    for baud in (BAUD, FALLBACK_BAUD):
        argv = [*programmer_args(role, baud, port=port), *reads]
        result = run_command(
            Command(f"{label}-{role}", argv, SNAPSHOT_SECONDS, binary_stdout=True), emit
        )
        if not failed(result) and len(result.stdout) == expected:
            break
    if failed(result) or len(result.stdout) != expected:
        msg = f"{label} read failed"
        raise ValueError(msg)
    parts: dict[str, bytes] = {}
    offset = 0
    for memory in names:
        parts[memory] = result.stdout[offset : offset + sizes[memory]]
        offset += sizes[memory]
    return parts


def read_identity(emit: Emit, role: str, *, port: str | None = None) -> Identity:
    """Read the identity memories of whatever board sits on ``role``'s adapter; never writes."""
    return Identity(**read_memories(emit, role, IDENTITY_MEMORIES, "identity", port=port))


def read_snapshot(
    emit: Emit, role: str, *, expected_fuses: bytes, label: str = "snapshot"
) -> Snapshot:
    """Capture and validate protected memories of the enrolled target for ``role``."""
    canonical = DeviceRole.from_legacy(role)
    if canonical is None:
        msg = "unknown programming target"
        raise ValueError(msg)
    enrolled = load_hardware_registry(ENROLLMENT)[canonical]
    result = _read(f"{label}-{role}", role, emit)
    if failed(result) or len(result.stdout) != sum(SIZES.values()):
        msg = "snapshot failed; no further write permitted"
        raise ValueError(msg)
    snapshot = _split(result.stdout)
    if (
        snapshot.signature != SIGNATURE
        or snapshot.sernum != enrolled.serial_number
        or snapshot.lock != UNLOCKED
    ):
        msg = "identity/length/unlocked-state mismatch"
        raise ValueError(msg)
    if snapshot.fuses != expected_fuses:
        msg = "fuses differ from the reviewed target; no fuse changes allowed"
        raise ValueError(msg)
    return snapshot


def require_preserved(before: Snapshot, after: Snapshot, first: int, end: int) -> None:
    """Reject any change outside the explicitly approved Flash page range."""
    for name in ("signature", "sernum", "fuses", "eeprom", "lock", "usersig"):
        if getattr(before, name) != getattr(after, name):
            msg = f"unapproved {name} change; stop for recovery inspection"
            raise ValueError(msg)
    if before.flash[:first] != after.flash[:first] or before.flash[end:] != after.flash[end:]:
        msg = "Flash outside approved page range changed; stop for recovery inspection"
        raise ValueError(msg)
