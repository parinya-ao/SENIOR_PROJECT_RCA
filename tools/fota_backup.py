"""Full-memory backup of a board: two agreeing reads, private files, hashes for plan binding."""

import hashlib
import os
from collections.abc import Callable, Mapping
from pathlib import Path

from tools.adapters.avrdude import read_memories
from tools.adapters.commands import Emit
from tools.device_detection.hardware_registry import EnrolledDevice

BACKUP_ROOT = Path.home() / ".config/rca-fota-lab/backups"
MEMORIES = ("signature", "sernum", "flash", "eeprom", "fuses", "lock", "usersig")
Reader = Callable[[Emit, str, tuple[str, ...], str], dict[str, bytes]]
FILE_MODE = 0o600
FOLDER_MODE = 0o700


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def baseline(root: Path, serial: str) -> dict[str, str]:
    """Return the SHA-256 of every stored memory of ``serial``; raise if none is stored."""
    folder = root / serial
    return {name: _sha((folder / f"{name}.bin").read_bytes()) for name in MEMORIES}


def _store(folder: Path, memory: Mapping[str, bytes]) -> None:
    folder.mkdir(mode=FOLDER_MODE, parents=True, exist_ok=True)
    for name, data in memory.items():
        descriptor = os.open(
            folder / f"{name}.bin", os.O_WRONLY | os.O_CREAT | os.O_EXCL, FILE_MODE
        )
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)


def take(
    emit: Emit,
    role: str,
    enrolled: EnrolledDevice,
    root: Path = BACKUP_ROOT,
    reader: Reader = read_memories,
) -> dict[str, str]:
    """Read the board twice, require agreement and the enrolled serial, store, verify, hash."""
    first = reader(emit, role, MEMORIES, "backup-a")
    second = reader(emit, role, MEMORIES, "backup-b")
    if first != second:
        msg = "backup passes differ; the read is not stable"
        raise ValueError(msg)
    if first["sernum"] != enrolled.serial_number:
        msg = "backup serial differs from the enrolled board"
        raise ValueError(msg)
    serial = enrolled.serial_number.hex()
    folder = root / serial
    if folder.exists():
        if baseline(root, serial) != {name: _sha(first[name]) for name in MEMORIES}:
            msg = "board differs from the stored backup; the first backup is never overwritten"
            raise ValueError(msg)
        return baseline(root, serial)
    _store(folder, first)
    stored = baseline(root, serial)
    if stored != {name: _sha(first[name]) for name in MEMORIES}:
        msg = "stored backup does not verify"
        raise ValueError(msg)
    return stored
