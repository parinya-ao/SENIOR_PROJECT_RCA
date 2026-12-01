"""Lab-only Receiver image: digest-gated, page-scoped write of the SD probe firmware."""

import hashlib
import re
import secrets
import time
from collections.abc import Callable, Mapping
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from tools.adapters import avrdude, commands
from tools.adapters.capture import Capture
from tools.adapters.commands import ROOT, Emit
from tools.contract.loader import load_contract
from tools.adapters import board_discovery
from tools.device_detection.board_identity import require
from tools.device_detection.evidence import DeviceRole
from tools.device_detection.hardware_registry import load_hardware_registry
from tools.device_detection.firmware_events import StreamKind
from tools.firmware.adapters.intel_hex import parse_intel_hex
from tools.fota_backup import BACKUP_ROOT, baseline, take
from tools.fota_hil import (
    provisioned_fuses,
    BASELINE,
    OUTSIDE,
    LabTarget,
    authorize,
    digest,
    exact_hex,
    note,
    program_range,
)

LAB_HEX = ROOT / "lab/sd_lab/.pio/build/sd_lab/firmware.hex"
ROLE = "receiver"
LAB_PAGES = 60
# (command id, file on the card, size, first line): ASCII files for the SD check.
SD_FILES = (
    ("A", "a.bin", 512, "HELLO world 1"),
    ("B", "b.bin", 512, "HELLO world 2"),
    ("R", "r100k.bin", 102400, "HELLO world 3"),
)
SECTOR_BYTES = 512
COMMAND_SECONDS = 20.0
STREAM_SECONDS = 60.0
OUTPUT_BYTES = 48
_OK = "0"
BOOT_MESSAGE = "[RECEIVER] SDLAB_READY f_cpu=4000000"
_DONE = re.compile(r"\[RECEIVER\] SDLAB_DONE (\S+) result=(\d+) length=(\d+) drops=(\d+)")
_INPUT = re.compile(r"\[RECEIVER\] SD_IN (\d+) (\d+)")
_OUTPUT = re.compile(r"\[RECEIVER\] SD_OUT (\d+) ([0-9a-fA-F]+)")
_OFF = "[RECEIVER] SD_OFF disk=01"


def original_receiver(*, provisioned: bool = False) -> LabTarget:
    """Resolve the enrolled Receiver by its AVR serial; the lab image is written only to it."""
    receiver = load_hardware_registry()[DeviceRole.TRACKER]
    found = board_discovery.discover({DeviceRole.TRACKER: receiver})
    fuses = provisioned_fuses(receiver.fuses) if provisioned else receiver.fuses
    return LabTarget(receiver.serial_number, fuses, require(found, DeviceRole.TRACKER))


def identify_original(
    emit: Emit, target: LabTarget, *, provisioned: bool = False
) -> avrdude.Identity:
    """Verify identity, lock state and the BOOTSIZE prerequisite (0x00, or the provisioned one)."""
    if (
        not Path(target.port_path).exists()
        or commands.run_command(
            commands.Command("owners-original", ["fuser", target.port_path], 10.0), emit
        ).code
        != commands.FUSER_UNUSED
    ):
        msg = "original Receiver adapter missing or already owned"
        raise OSError(msg)
    found = avrdude.read_identity(emit, ROLE, port=target.port_path)
    boot_offset = load_contract(ROOT).fuses.bootsize_offset
    if (
        found.signature != avrdude.SIGNATURE
        or found.sernum != target.serial_number
        or found.fuses != target.fuses
        or (found.fuses[boot_offset] != 0 and not provisioned)
        or found.lock != avrdude.UNLOCKED
    ):
        msg = "original Receiver identity, BOOTSIZE=0x00, reviewed fuses or lock check failed"
        raise ValueError(msg)
    return found


def backup_original(
    emit: Emit, target: LabTarget, root: Path = BACKUP_ROOT, *, provisioned: bool = False
) -> dict[str, str]:
    """Capture two matching snapshots without overwriting an existing backup."""
    identify_original(emit, target, provisioned=provisioned)
    return take(
        emit, ROLE, target, root=root, reader=partial(avrdude.read_memories, port=target.port_path)
    )


def lab_row(
    path: Path, page_bytes: int, flash_bytes: int, state: Mapping[str, str]
) -> dict[str, Any]:
    """Describe the lab HEX as a write of the fixed authorized pages, padded with erased bytes."""
    data = path.read_bytes()
    memory = parse_intel_hex(data.decode("ascii"))
    if not memory or min(memory) != 0 or max(memory) >= flash_bytes:
        msg = "lab HEX must be a standalone Flash image starting at 0x0000"
        raise ValueError(msg)
    end = LAB_PAGES * page_bytes
    if max(memory) >= end:
        msg = f"lab image exceeds the authorized pages 0-{LAB_PAGES - 1}"
        raise ValueError(msg)
    return {
        "write_range": [0, end],
        "flash_region": [0, flash_bytes],
        "files": {"hex": {"file": path.name, "sha256": hashlib.sha256(data).hexdigest()}},
        BASELINE: dict(state),
    }


def lab_plan(
    path: Path = LAB_HEX, root: Path = BACKUP_ROOT, *, provisioned: bool = False
) -> Mapping[str, Any]:
    """Return every fact an approval of the lab write covers, bound to the backed-up board state."""
    contract = load_contract(ROOT)
    target = original_receiver(provisioned=provisioned)
    serial = target.serial_number.hex()
    boot = target.fuses[contract.fuses.bootsize_offset]
    if boot != 0 and not provisioned:
        msg = "standalone lab image requires reviewed BOOTSIZE=0x00"
        raise ValueError(msg)
    row = lab_row(
        path, contract.geometry.page_bytes, contract.geometry.flash_bytes, baseline(root, serial)
    )
    first, end = row["write_range"]
    backed_up = (root / serial / "flash.bin").read_bytes()
    row[BASELINE][OUTSIDE] = hashlib.sha256(backed_up[:first] + backed_up[end:]).hexdigest()
    return {
        "role": ROLE,
        "serial": serial,
        "bootsize": f"{boot:#04x}",
        "provisioned": provisioned,
        "port": target.port_path,
        "write": row["write_range"],
        "erase": {
            "scope": "pages",
            "first_page": first // contract.geometry.page_bytes,
            "last_page": end // contract.geometry.page_bytes - 1,
            "chip_erase": False,
        },
        BASELINE: row[BASELINE],
        "image_sha256": row["files"]["hex"]["sha256"],
        "operations": ["page-scoped erase and write of the SD probe image", "read-only readback"],
        "reset_vector": "replaced at 0x0000 in BOOT",
        "writes": [],
        "protected": ["fuses", "eeprom", "userrow", "lock", "flash outside the write range"],
    }


def flash_lab(
    emit: Emit,
    approval: str | None,
    path: Path = LAB_HEX,
    root: Path = BACKUP_ROOT,
    *,
    provisioned: bool = False,
) -> str:
    """Write the lab image after the exact plan is approved and return the plan digest."""
    plan = lab_plan(path, root, provisioned=provisioned)
    authorize(approval, dict(plan))
    target = original_receiver(provisioned=provisioned)
    identify_original(emit, target, provisioned=provisioned)
    contract = load_contract(ROOT)
    with TemporaryDirectory(prefix="rca-sd-lab-") as folder:
        staged = Path(folder) / path.name
        staged.write_bytes(path.read_bytes())
        row = lab_row(
            staged, contract.geometry.page_bytes, contract.geometry.flash_bytes, plan[BASELINE]
        )
        if (
            row["files"]["hex"]["sha256"] != plan["image_sha256"]
            or row["write_range"] != plan["write"]
        ):
            msg = "lab HEX changed after approval"
            raise ValueError(msg)
        program_range(emit, ROLE, row, "lab", staged.parent, target=target)
    return digest(dict(plan))


def _check_capture(capture: Capture, since: int) -> None:
    integrity = capture.integrity(ROLE)
    if (
        integrity.overflowed
        or integrity.partial_lines
        or integrity.decode_errors
        or integrity.exited
        or any(
            line.sequence > since
            and line.generation == capture.generations[ROLE]
            and line.stream in (StreamKind.STDOUT, StreamKind.STDERR)
            and line.truncated
            for line in capture.history
        )
    ):
        msg = f"SD capture incomplete or disconnected: {integrity}"
        raise OSError(msg)


def sd_command(
    capture: Capture, command: str, length: int = 0, consume: Callable[[str], None] | None = None
) -> list[str]:
    """Send a command, consume any stream frames, and require a fresh success reply."""
    cursor = capture.sequence
    capture.send(ROLE, command)
    lines: list[str] = []
    timeout = STREAM_SECONDS if consume else COMMAND_SECONDS
    deadline = time.monotonic() + (3600.0 if consume else timeout)

    def has_lines() -> bool:
        return bool(capture.fresh_lines(ROLE, cursor))

    while (remaining := min(timeout, deadline - time.monotonic())) > 0 and capture.wait(
        has_lines, remaining
    ):
        capture.pump(0)
        _check_capture(capture, cursor)
        batch = capture.fresh_lines(ROLE, cursor)
        cursor = capture.sequence
        if any(line.startswith(("[RECEIVER] SDLAB_RESET", BOOT_MESSAGE)) for line in batch):
            msg = f"unexpected reset during SD command {command}"
            raise OSError(msg)
        replies = [reply.groups() for line in batch if (reply := _DONE.fullmatch(line))]
        for line in batch:
            if consume and line.startswith(("[RECEIVER] SD_IN ", "[RECEIVER] SD_OUT ")):
                consume(line)
            elif consume is None or line == _OFF:
                lines.append(line)
        if replies:
            if replies != [(command, _OK, str(length), _OK)]:
                msg = f"SD command {command} failed: {replies}"
                raise OSError(msg)
            return lines
    msg = f"SD command {command} timed out"
    raise OSError(msg)


def ascii_payload(header: str, size: int, token: Callable[[int], str] = secrets.token_hex) -> bytes:
    """Return ``size`` ASCII bytes: the header line, then random ``keyNNNNN=hex`` lines."""
    out = f"{header}\n".encode("ascii")
    number = 1
    while (left := size - len(out)) > 0:
        fixed = len(f"key{number:05}=") + 1
        if left < fixed + 1:
            msg = f"size {size} is too small to end on a whole line"
            raise ValueError(msg)
        digits = min(32, left - fixed)
        if 0 < left - fixed - digits < fixed + 1:
            digits = left - 2 * fixed - 1
            if digits < 1:
                msg = f"size {size} is too small to end on a whole line"
                raise ValueError(msg)
        out += f"key{number:05}={token(16)[:digits]}\n".encode("ascii")
        number += 1
    return out


def _read_frame(line: str, offset: int, length: int) -> bytes:
    match = _OUTPUT.fullmatch(line)
    size = min(OUTPUT_BYTES, length - offset)
    if size <= 0 or match is None or int(match[1]) != offset or len(match[2]) != 2 * size:
        msg = f"invalid SD read frame at offset {offset}: {line}"
        raise OSError(msg)
    return bytes.fromhex(match[2])


def stream_file(capture: Capture, file_id: str, payload: bytes) -> dict[str, Any]:
    """Send ``payload`` into one card file, read it back after reopening, and compare every byte."""
    length = len(payload)
    sent = received = mismatches = 0
    first_mismatch = None
    readback = bytearray()

    def exchange(line: str) -> None:
        nonlocal sent, received, mismatches, first_mismatch
        if line.startswith("[RECEIVER] SD_IN "):
            match = _INPUT.fullmatch(line)
            size = min(SECTOR_BYTES, length - sent)
            if size <= 0 or match is None or tuple(map(int, match.groups())) != (sent, size):
                msg = f"invalid SD write request at offset {sent}: {line}"
                raise OSError(msg)
            capture.send(ROLE, payload[sent : sent + size].hex().upper())
            sent += size
            return
        if sent != length:
            msg = f"incomplete write: {sent}/{length}"
            raise OSError(msg)
        data = _read_frame(line, received, length)
        readback.extend(data)
        differing = [
            i for i, (a, b) in enumerate(zip(payload[received:], data, strict=False)) if a != b
        ]
        mismatches += len(differing)
        if differing and first_mismatch is None:
            first_mismatch = received + differing[0]
        capture.send(ROLE, "+")
        received += len(data)

    written = sd_command(capture, f"C{file_id}", length, exchange)
    if written.count(_OFF) != 1:
        msg = f"missing rail-off evidence for C{file_id}"
        raise OSError(msg)
    if sent != length or received != length:
        msg = f"incomplete transfer for C{file_id}: sent {sent}, read {received}, expected {length}"
        raise OSError(msg)
    return {
        "bytes": length,
        "sha256": hashlib.sha256(payload).hexdigest(),
        "mismatches": mismatches,
        "first_mismatch": first_mismatch,
        "text": bytes(readback).decode("ascii", errors="replace"),
    }


def check_files(capture: Capture) -> dict[str, Any]:
    """Write and verify a.bin, b.bin (different ASCII) and the 100 KiB ASCII file."""
    files: list[dict[str, Any]] = []
    for file_id, name, size, header in SD_FILES:
        result = stream_file(capture, file_id, ascii_payload(header, size))
        text = result.pop("text")
        note(commands.terminal_emit, "sd-readback", {"file": name, **result})
        if result["mismatches"]:
            msg = f"SD read-back mismatch in {name} at {result['first_mismatch']}"
            raise OSError(msg)
        files.append({"file": name, **result, "text": text})
    if files[0]["sha256"] == files[1]["sha256"]:
        msg = "a.bin and b.bin are identical"
        raise OSError(msg)
    total = sum(item["bytes"] for item in files)
    return {
        "files": files,
        "files_verified": len(files),
        "bytes_written": total,
        "bytes_read": total,
        "mismatches": sum(item["mismatches"] for item in files),
    }


def verify_installed(emit: Emit, target: LabTarget) -> str:
    """Check the original target and exact lab image before opening the command capture."""
    identify_original(emit, target)
    contract = load_contract(ROOT)
    row = lab_row(LAB_HEX, contract.geometry.page_bytes, contract.geometry.flash_bytes, {})
    start, end = row["write_range"]
    _, expected = exact_hex(row, (start, end), LAB_HEX.parent)
    memories = avrdude.read_memories(
        emit, ROLE, ("sernum", "flash"), "lab-check", port=target.port_path
    )
    if memories["sernum"] != target.serial_number or memories["flash"][start:end] != expected:
        msg = "original Receiver does not contain the verified standalone lab image"
        raise ValueError(msg)
    return str(row["files"]["hex"]["sha256"])
