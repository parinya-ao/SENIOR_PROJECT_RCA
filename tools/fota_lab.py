"""Lab-only Receiver image: digest-gated, page-scoped write of the SD probe firmware."""

import hashlib
import re
import tomllib
from collections.abc import Mapping
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from tools.adapters import avrdude
from tools.adapters.capture import Capture
from tools.adapters.commands import ROOT, Emit
from tools.contract.loader import load_contract
from tools.device_detection.hardware_registry import EnrolledDevice
from tools.device_detection.firmware_events import StreamKind
from tools.firmware.adapters.intel_hex import parse_intel_hex
from tools.fota_backup import BACKUP_ROOT, baseline, take
from tools.fota_hil import BASELINE, OUTSIDE, authorize, digest, exact_hex, program_range

LAB_HEX = ROOT / "lab/sd_lab/.pio/build/sd_lab/firmware.hex"
ROLE = "receiver"
ORIGINAL_SERIAL = "42032240221092150158013400000000"
TRIAL_COUNT = 10
TRANSFER_SIZES = (1, 127, 128, 511, 512, 513, 1024, 4096)
TRIAL_BYTES = 512
COMMAND_SECONDS = 20.0
BOOT_MESSAGE = "[RECEIVER] SDLAB_READY f_cpu=4000000"
_DONE = re.compile(r"\[RECEIVER\] SDLAB_DONE (.) result=(\d+) length=(\d+) drops=(\d+)")
_VOLUME = re.compile(r"\[RECEIVER\] SD_VOLUME start=(\d+) sectors=(\d+) capacity=(\d+)")


def original_receiver() -> EnrolledDevice:
    """Resolve only the original board named in the approved SD experiment."""
    with (ROOT / "hardware/retired.toml").open("rb") as source:
        entries = tomllib.load(source)[ROLE]
    for entry in entries:
        if entry["device_serial_hex"] == ORIGINAL_SERIAL:
            return EnrolledDevice(
                entry["port_path"],
                bytes.fromhex(ORIGINAL_SERIAL),
                bytes.fromhex(entry["fuses_hex"]),
            )
    msg = "original Receiver is absent from the retired hardware inventory"
    raise ValueError(msg)


def identify_original(emit: Emit, target: EnrolledDevice) -> avrdude.Identity:
    """Verify identity, lock state and the standalone BOOTSIZE prerequisite."""
    found = avrdude.read_identity(emit, ROLE, port=target.port_path)
    boot_offset = load_contract(ROOT).fuses.bootsize_offset
    if (
        found.signature != avrdude.SIGNATURE
        or found.sernum != target.serial_number
        or found.fuses != target.fuses
        or found.fuses[boot_offset] != 0
        or found.lock != avrdude.UNLOCKED
    ):
        msg = "original Receiver identity, BOOTSIZE=0x00, reviewed fuses or lock check failed"
        raise ValueError(msg)
    return found


def backup_original(emit: Emit, target: EnrolledDevice) -> dict[str, str]:
    """Capture two matching snapshots without overwriting an existing backup."""
    identify_original(emit, target)
    return take(emit, ROLE, target, reader=partial(avrdude.read_memories, port=target.port_path))


def lab_row(
    path: Path, page_bytes: int, flash_bytes: int, state: Mapping[str, str]
) -> dict[str, Any]:
    """Describe the lab HEX as a page-rounded write at the start of Flash on a backed-up board."""
    data = path.read_bytes()
    memory = parse_intel_hex(data.decode("ascii"))
    if not memory or min(memory) != 0 or max(memory) >= flash_bytes:
        msg = "lab HEX must be a standalone Flash image starting at 0x0000"
        raise ValueError(msg)
    end = -(-(max(memory) + 1) // page_bytes) * page_bytes
    return {
        "write_range": [0, end],
        "flash_region": [0, flash_bytes],
        "files": {"hex": {"file": path.name, "sha256": hashlib.sha256(data).hexdigest()}},
        BASELINE: dict(state),
    }


def lab_plan(path: Path = LAB_HEX, root: Path = BACKUP_ROOT) -> Mapping[str, Any]:
    """Return every fact an approval of the lab write covers, bound to the backed-up board state."""
    contract = load_contract(ROOT)
    target = original_receiver()
    serial = target.serial_number.hex()
    if target.fuses[contract.fuses.bootsize_offset] != 0:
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
        "bootsize": "0x00",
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
        "writes": [],
        "protected": ["fuses", "eeprom", "userrow", "lock", "flash outside the write range"],
    }


def flash_lab(
    emit: Emit, approval: str | None, path: Path = LAB_HEX, root: Path = BACKUP_ROOT
) -> str:
    """Write the lab image after the exact plan is approved and return the plan digest."""
    plan = lab_plan(path, root)
    authorize(approval, dict(plan))
    target = original_receiver()
    identify_original(emit, target)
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


def sd_command(capture: Capture, command: str, length: int = 0) -> list[str]:
    """Send one byte and require complete, fresh firmware evidence before advancing."""
    since = capture.send(ROLE, command)

    def done() -> bool:
        return any(
            line.startswith(f"[RECEIVER] SDLAB_DONE {command} ")
            for line in capture.fresh_lines(ROLE, since)
        )

    if not capture.wait(done, COMMAND_SECONDS):
        msg = f"SD command {command} timed out"
        raise OSError(msg)
    capture.pump(0)
    lines = capture.fresh_lines(ROLE, since)
    replies = [reply.groups() for line in lines if (reply := _DONE.fullmatch(line))]
    integrity = capture.integrity(ROLE)
    if (
        replies != [(command, "0", str(length), "0")]
        or integrity.overflowed
        or integrity.partial_lines
        or integrity.decode_errors
        or any(
            line.sequence > since
            and line.generation == capture.generations[ROLE]
            and line.stream is StreamKind.STDOUT
            and line.truncated
            for line in capture.history
        )
    ):
        msg = f"SD command {command} failed or capture incomplete: {replies}"
        raise OSError(msg)
    return lines


def media_plan(lines: list[str], image_sha256: str) -> dict[str, Any]:
    """Bind every authorized file operation to the observed FAT volume and lab image."""
    volumes = [match.groups() for line in lines if (match := _VOLUME.fullmatch(line))]
    if len(volumes) != 1:
        msg = "capture does not contain exactly one mounted FAT volume"
        raise ValueError(msg)
    start, sectors, capacity = map(int, volumes[0])
    if not (0 < start < capacity and 0 < sectors <= capacity - start):
        msg = "mounted FAT volume bounds exceed the observed SD capacity"
        raise ValueError(msg)
    return {
        "serial": ORIGINAL_SERIAL,
        "image_sha256": image_sha256,
        "fat_lba": [start, start + sectors],
        "capacity_sectors": capacity,
        "path": "0:/SDTEST.BIN",
        "create_new_bytes": TRIAL_BYTES,
        "append_trials": [TRIAL_BYTES] * TRIAL_COUNT,
        "append_matrix": TRANSFER_SIZES,
        "verify": "read every byte after intentional MCU reset",
    }


def verify_installed(emit: Emit, target: EnrolledDevice) -> str:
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


def run_sd_write(capture: Capture, approval: str | None, plan: dict[str, Any]) -> int:
    """Execute only the approved file operations and verify persistence after reset."""
    authorize(approval, plan)
    length = TRIAL_BYTES
    sd_command(capture, "w", length)
    for _ in range(TRIAL_COUNT):
        length += TRIAL_BYTES
        sd_command(capture, "t", length)
    for index, size in enumerate(TRANSFER_SIZES, 1):
        length += size
        sd_command(capture, str(index), length)
    since = capture.sequence
    capture.connect(ROLE, reset=True)
    if not capture.wait(
        lambda: BOOT_MESSAGE in capture.fresh_lines(ROLE, since),
        COMMAND_SECONDS,
    ):
        msg = "SD lab did not become ready after reset"
        raise OSError(msg)
    sd_command(capture, "r")
    if media_plan(sd_command(capture, "f"), plan["image_sha256"]) != plan:
        msg = "FAT partition bounds changed after reset"
        raise ValueError(msg)
    sd_command(capture, "v", length)
    return length
