"""Lab-only Receiver image: digest-gated, page-scoped write of the SD probe firmware."""

import hashlib
import re
import time
import tomllib
from collections.abc import Callable, Mapping
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from tools.adapters import avrdude, commands
from tools.adapters.capture import Capture
from tools.adapters.commands import ROOT, Emit
from tools.contract.loader import load_contract
from tools.device_detection.hardware_registry import EnrolledDevice
from tools.device_detection.firmware_events import StreamKind
from tools.firmware.adapters.intel_hex import parse_intel_hex
from tools.fota_backup import BACKUP_ROOT, baseline, take
from tools.fota_hil import BASELINE, OUTSIDE, authorize, digest, exact_hex, note, program_range

LAB_HEX = ROOT / "lab/sd_lab/.pio/build/sd_lab/firmware.hex"
ROLE = "receiver"
ORIGINAL_SERIAL = "42032240221092150158013400000000"
TRIAL_COUNT = 10
TRANSFER_SIZES = (1, 127, 128, 511, 512, 513, 1024, 4096)
STANDALONE_SIZES = (0, 1, 16, 255, 256, 511, 512, 513, 1023, 1024, 4096, 4097, 12544, 65536)
STREAM_CASES = (7, 8, 11, 13, 14)
TRIAL_BYTES = 512
COMMAND_SECONDS = 20.0
STREAM_SECONDS = 60.0
OUTPUT_BYTES = 48
MAX_TRIAL = 999
BOOT_MESSAGE = "[RECEIVER] SDLAB_READY f_cpu=4000000"
_DONE = re.compile(r"\[RECEIVER\] SDLAB_DONE (\S+) result=(\d+) length=(\d+) drops=(\d+)")
_VOLUME = re.compile(r"\[RECEIVER\] SD_VOLUME start=(\d+) sectors=(\d+) capacity=(\d+)")
_MEDIA = re.compile(r"\[RECEIVER\] SD_MEDIA id=([0-9A-F]{8})")
_INPUT = re.compile(r"\[RECEIVER\] SD_IN (\d+) (\d+)")
_OUTPUT = re.compile(r"\[RECEIVER\] SD_OUT (\d+) ([0-9a-fA-F]+)")
_OFF = "[RECEIVER] SD_OFF disk=01"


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
        or found.fuses[boot_offset] != 0
        or found.lock != avrdude.UNLOCKED
    ):
        msg = "original Receiver identity, BOOTSIZE=0x00, reviewed fuses or lock check failed"
        raise ValueError(msg)
    return found


def backup_original(emit: Emit, target: EnrolledDevice, root: Path = BACKUP_ROOT) -> dict[str, str]:
    """Capture two matching snapshots without overwriting an existing backup."""
    identify_original(emit, target)
    return take(
        emit, ROLE, target, root=root, reader=partial(avrdude.read_memories, port=target.port_path)
    )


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
        "reset_vector": "replaced at 0x0000 in BOOT",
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
            if replies != [(command, "0", str(length), "0")]:
                msg = f"SD command {command} failed: {replies}"
                raise OSError(msg)
            return lines
    msg = f"SD command {command} timed out"
    raise OSError(msg)


def _pattern(offset: int, size: int) -> bytes:
    return bytes(((i * 29) ^ (i >> 8)) & 0xFF for i in range(offset, offset + size))


def _suffix(case: int, trial: int) -> str:
    if not 1 <= case <= len(STANDALONE_SIZES) or not 1 <= trial <= MAX_TRIAL:
        msg = "SD case or trial is out of range"
        raise ValueError(msg)
    return f"{case:02}{trial:03}"


def _read_frame(line: str, offset: int, length: int) -> bytes:
    match = _OUTPUT.fullmatch(line)
    size = min(OUTPUT_BYTES, length - offset)
    if size <= 0 or match is None or int(match[1]) != offset or len(match[2]) != 2 * size:
        msg = f"invalid SD read frame at offset {offset}: {line}"
        raise OSError(msg)
    return bytes.fromhex(match[2])


def _stream_write(
    capture: Capture,
    suffix: str,
    length: int,
    transfer: tuple[Callable[[str], None], Callable[[str], None]],
    *,
    power_cycle: bool,
) -> None:
    send_data, receive_data = transfer

    def exchange_data(line: str) -> None:
        if line.startswith("[RECEIVER] SD_IN "):
            send_data(line)
        else:
            receive_data(line)

    if power_cycle:
        written = sd_command(capture, f"W{suffix}", length, send_data)
    else:
        written = sd_command(capture, f"C{suffix}", length, exchange_data)
    if written.count(_OFF) != 1:
        msg = f"missing rail-off evidence for S{suffix}.BIN"
        raise OSError(msg)


def stream_case(
    capture: Capture, case: int, trial: int, *, power_cycle: bool = True
) -> dict[str, Any]:
    """Supply a file and compare its actual bytes after reopening it."""
    suffix = _suffix(case, trial)
    length = STANDALONE_SIZES[case - 1]
    expected, actual = hashlib.sha256(), hashlib.sha256()
    sent = received = mismatches = 0
    first_mismatch = None

    def send_data(line: str) -> None:
        nonlocal sent
        match = _INPUT.fullmatch(line)
        size = min(TRIAL_BYTES, length - sent)
        if size <= 0 or match is None or tuple(map(int, match.groups())) != (sent, size):
            msg = f"invalid SD write request at offset {sent}: {line}"
            raise OSError(msg)
        data = _pattern(sent, size)
        capture.send(ROLE, data.hex().upper())
        expected.update(data)
        sent += size

    def receive_data(line: str) -> None:
        nonlocal received, mismatches, first_mismatch
        if sent != length:
            msg = f"incomplete write for S{suffix}.BIN: {sent}/{length}"
            raise OSError(msg)
        data = _read_frame(line, received, length)
        actual.update(data)
        for index, (before, after) in enumerate(
            zip(_pattern(received, len(data)), data, strict=True)
        ):
            different = before != after
            mismatches += int(different)
            if different and first_mismatch is None:
                first_mismatch = received + index
        capture.send(ROLE, "+")
        received += len(data)

    _stream_write(capture, suffix, length, (send_data, receive_data), power_cycle=power_cycle)
    if sent != length:
        msg = f"incomplete write for S{suffix}.BIN: {sent}/{length}"
        raise OSError(msg)
    if power_cycle:
        sd_command(capture, f"V{suffix}", length, receive_data)
    if received != length:
        msg = f"incomplete read-back for S{suffix}.BIN: {received}/{length}"
        raise OSError(msg)
    return {
        "file": f"S{suffix}.BIN",
        "bytes": received,
        "expected_sha256": expected.hexdigest(),
        "actual_sha256": actual.hexdigest(),
        "mismatches": mismatches,
        "first_mismatch": first_mismatch,
    }


def _volume_plan(lines: list[str], image_sha256: str) -> dict[str, Any]:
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
    }


def media_plan(lines: list[str], image_sha256: str) -> dict[str, Any]:
    """Bind the legacy write to the observed FAT volume and lab image."""
    return {
        **_volume_plan(lines, image_sha256),
        "path": "0:/SDTEST.BIN",
        "create_new_bytes": TRIAL_BYTES,
        "append_trials": [TRIAL_BYTES] * TRIAL_COUNT,
        "append_matrix": TRANSFER_SIZES,
        "verify": "read every byte after intentional MCU reset",
    }


def stream_plan(lines: list[str], image_sha256: str, trial: int) -> dict[str, Any]:
    """Bind exclusive file creation to this Receiver, lab image and observed FAT volume."""
    ids = [match[1] for line in lines if (match := _MEDIA.fullmatch(line))]
    if len(ids) != 1:
        msg = "standalone stream requires one observed FAT volume ID"
        raise ValueError(msg)
    return {
        **_volume_plan(lines, image_sha256),
        "fat_volume_id": ids[0],
        "trial": trial,
        "create_new": {
            f"S{_suffix(case, trial)}.BIN": STANDALONE_SIZES[case - 1] for case in STREAM_CASES
        },
        "verify": "unmount, switch shared rails off, reinitialize, reopen read-only and stream",
    }


def run_sd_case(capture: Capture, case: int, trial: int, *, power_cycle: bool) -> None:
    """Report one file's evidence and stop if any byte differs."""
    outcome = stream_case(capture, case, trial, power_cycle=power_cycle)
    note(commands.terminal_emit, "sd-readback", outcome)
    if outcome["mismatches"]:
        msg = f"SD read-back mismatch in {outcome['file']} at {outcome['first_mismatch']}"
        raise OSError(msg)


def run_sd_stream(capture: Capture, approval: str | None, plan: dict[str, Any]) -> None:
    """Run the approved sizes in order and report the first failed physical boundary."""
    authorize(approval, plan)
    for case in STREAM_CASES:
        run_sd_case(capture, case, plan["trial"], power_cycle=True)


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
    if media_plan(sd_command(capture, "f"), plan["image_sha256"]) != plan:
        msg = "FAT partition bounds changed after reset"
        raise ValueError(msg)
    sd_command(capture, "v", length)
    return length
