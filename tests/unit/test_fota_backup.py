"""A backup is two agreeing full reads, stored privately, and the write plan binds to it."""

import hashlib
import stat
from pathlib import Path

import pytest

from tools import fota_backup, fota_hil
from tools.adapters.avrdude import Snapshot
from tools.device_detection.hardware_registry import EnrolledDevice

SERIAL = bytes([7]) * 16
ENROLLED = EnrolledDevice("/dev/serial/by-path/a-port0", SERIAL, bytes(16))
MEMORY = {
    "signature": bytes.fromhex("1e970a"),
    "sernum": SERIAL,
    "flash": bytes(range(256)) * 512,
    "eeprom": b"\xff" * 512,
    "fuses": bytes(16),
    "lock": bytes.fromhex("5cc5c55c"),
    "usersig": b"\xff" * 32,
}


def reader(*passes: dict[str, bytes]):
    """Return a reader that serves ``passes`` in order."""
    served = iter(passes)
    return lambda _emit, _role, _names, _label: next(served)


def test_backup_stores_every_memory_privately_and_reports_hashes(tmp_path: Path) -> None:
    """Both passes agree: files exist, are owner-only, and match their reported hashes."""
    hashes = fota_backup.take(print, "receiver", ENROLLED, tmp_path, reader(MEMORY, MEMORY))
    folder = tmp_path / SERIAL.hex()
    assert hashes["flash"] == hashlib.sha256(MEMORY["flash"]).hexdigest()
    assert (folder / "flash.bin").read_bytes() == MEMORY["flash"]
    assert stat.S_IMODE((folder / "usersig.bin").stat().st_mode) == 0o600
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700


def test_disagreeing_passes_halt_before_anything_is_stored(tmp_path: Path) -> None:
    """An unstable read is never a backup."""
    flipped = MEMORY | {"flash": b"\x01" + MEMORY["flash"][1:]}
    with pytest.raises(ValueError, match="passes differ"):
        fota_backup.take(print, "receiver", ENROLLED, tmp_path, reader(MEMORY, flipped))
    assert list(tmp_path.iterdir()) == []


def test_another_board_halts_the_backup(tmp_path: Path) -> None:
    """The serial must be the enrolled one."""
    other = MEMORY | {"sernum": bytes([9]) * 16}
    with pytest.raises(ValueError, match="serial"):
        fota_backup.take(print, "receiver", ENROLLED, tmp_path, reader(other, other))


def test_an_existing_different_backup_is_never_overwritten(tmp_path: Path) -> None:
    """The first backup of a board is the rollback source."""
    fota_backup.take(print, "receiver", ENROLLED, tmp_path, reader(MEMORY, MEMORY))
    changed = MEMORY | {"eeprom": b"\x00" * 512}
    with pytest.raises(ValueError, match="differs from the stored backup"):
        fota_backup.take(print, "receiver", ENROLLED, tmp_path, reader(changed, changed))


def test_an_identical_backup_is_accepted_again(tmp_path: Path) -> None:
    """Repeating a backup of an unchanged board is harmless."""
    first = fota_backup.take(print, "receiver", ENROLLED, tmp_path, reader(MEMORY, MEMORY))
    again = fota_backup.take(print, "receiver", ENROLLED, tmp_path, reader(MEMORY, MEMORY))
    assert first == again


def test_baseline_reads_hashes_back_from_the_stored_files(tmp_path: Path) -> None:
    """Plan binding uses the stored bytes, not the last read."""
    taken = fota_backup.take(print, "receiver", ENROLLED, tmp_path, reader(MEMORY, MEMORY))
    assert fota_backup.baseline(tmp_path, SERIAL.hex()) == taken
    with pytest.raises(FileNotFoundError):
        fota_backup.baseline(tmp_path, "00" * 16)


def test_a_changed_board_fails_the_baseline_check() -> None:
    """The write halts when the board no longer equals the backed-up state."""
    snapshot = Snapshot(
        MEMORY["signature"],
        SERIAL,
        MEMORY["flash"],
        MEMORY["eeprom"],
        MEMORY["fuses"],
        MEMORY["lock"],
    )
    good = {name: hashlib.sha256(MEMORY[name]).hexdigest() for name in MEMORY}
    fota_hil.require_baseline(snapshot, good)
    with pytest.raises(ValueError, match="differs from the approved baseline"):
        fota_hil.require_baseline(snapshot, good | {"eeprom": "0" * 64})
