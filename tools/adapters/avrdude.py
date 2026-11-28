"""Read-only protected-memory snapshots through avrdude; never writes."""

from pathlib import Path
from typing import Any

from tools.adapters.proof import ROOT, ProofRun
from tools.device_detection.evidence import DeviceRole
from tools.device_detection.hardware_registry import hardware_ports, load_hardware_registry

AVRDUDE = Path.home() / ".platformio/packages/tool-avrdude/avrdude"
AVRDUDE_CONF = AVRDUDE.with_name("avrdude.conf")
FLASH_SIZE = 131072
BAUD = 115_200
FALLBACK_BAUD = 57_600
EEPROM_SIZE = 512
FUSE_SIZE = 16
USERSIG_SIZE = 32
SIGNATURE = bytes.fromhex("1e970a")
UNLOCKED = bytes.fromhex("5cc5c55c")
Snapshot = dict[str, bytes]


def _read(proof: ProofRun, name: str, command: list[str], timeout: int) -> int:
    """Run a snapshot command with one bounded, lower-baud retry."""
    code = proof.command(name, command, timeout)[0]
    if code == 0 or int(command[command.index("-b") + 1]) <= FALLBACK_BAUD:
        return code
    retry = command.copy()
    retry[retry.index("-b") + 1] = str(FALLBACK_BAUD)
    return proof.command(f"{name}-baud57600", retry, timeout)[0]


def read_snapshot(
    proof: ProofRun, name: str, role: str = "receiver", *, reviewed_fuses: bytes | None = None
) -> Snapshot:
    """Capture and validate protected memories of the enrolled target for ``role``."""
    ports = hardware_ports(ROOT / "hardware/enrollment.toml")
    canonical = DeviceRole.from_legacy(role)
    if role not in ports or canonical is None:
        msg = "unknown programming target"
        raise ValueError(msg)
    enrolled = load_hardware_registry(ROOT / "hardware/enrollment.toml")[canonical]
    if enrolled.port_path != ports[role]:
        msg = "current target port differs from inventory"
        raise ValueError(msg)
    memories = ("signature", "sernum", "flash", "eeprom", "fuses", "lock")
    command = [
        str(AVRDUDE), "-N", "-C", str(AVRDUDE_CONF), "-p", "avr128da28", "-c", "serialupdi",
        "-P", ports[role], "-b", str(BAUD), "-D",
    ]  # fmt: skip
    for memory in memories:
        command += ["-U", f"{memory}:r:{proof.run_dir / f'{name}-{memory}.bin'}:r"]
    if _read(proof, name, command, 60):
        msg = "snapshot failed; no further write permitted"
        raise ValueError(msg)
    result = {memory: (proof.run_dir / f"{name}-{memory}.bin").read_bytes() for memory in memories}
    if (
        result["signature"] != SIGNATURE
        or result["sernum"] != enrolled.serial_number
        or len(result["flash"]) != FLASH_SIZE
        or len(result["fuses"]) != FUSE_SIZE
        or len(result["eeprom"]) != EEPROM_SIZE
        or result["lock"] != UNLOCKED
    ):
        msg = "identity/length/unlocked-state mismatch"
        raise ValueError(msg)
    if result["fuses"] != (enrolled.fuses if reviewed_fuses is None else reviewed_fuses):
        msg = "fuses differ from the reviewed target; no fuse changes allowed"
        raise ValueError(msg)
    return result


def require_preserved(before: Any, after: Any, first: int, end: int) -> None:
    """Reject any change outside the explicitly approved Flash page range."""
    for name in ("signature", "sernum", "fuses", "eeprom", "lock"):
        if before[name] != after[name]:
            msg = f"unapproved {name} change; stop for recovery inspection"
            raise ValueError(msg)
    if (
        before["flash"][:first] != after["flash"][:first]
        or before["flash"][end:] != after["flash"][end:]
    ):
        msg = "Flash outside approved page range changed; stop for recovery inspection"
        raise ValueError(msg)
