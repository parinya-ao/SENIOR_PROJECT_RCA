"""Run the enrolled AVR FOTA campaign, with a no-I/O dry run by default."""

import argparse
import fcntl
import hashlib
import json
import os
import stat
import struct
from collections.abc import Mapping
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any, BinaryIO, cast

from tools.adapters import avrdude, board_discovery, commands
from tools.adapters.avrdude import (
    Snapshot,
    enrolled_fuses,
    programmer_args,
    read_snapshot,
    require_preserved,
    same_target_args,
)
from tools.adapters.commands import Command, Emit
from tools.adapters.sd_link import open_card
from tools.device_detection.evidence import DeviceRole
from tools.device_detection.firmware_identity import normalize_ihex_region
from tools.device_detection.hardware_registry import EnrolledDevice
from tools.firmware.adapters.intel_hex import parse_intel_hex
from tools.firmware.artifacts import ARTIFACTS, CONFIG, MANIFEST_SCHEMA
from tools.fota_media import (
    KEY_BYTES,
    SECTOR_BYTES,
    golden_header_offset,
    golden_key,
    image_header,
    inspect_sd,
    receiver_eeprom,
)
from tools.fota_oracle import BootOracle, TransferOracle
from tools.generation import protocol as fota_config
from tools.quality import gate

BLKGETSIZE64 = 0x80081272
BLKSSZGET = 0x1268
BOOT_TIMEOUT = 45.0
PREPARE_PROVISION = "prepare-provision"
SUCCEEDED = "PASS"
FAIL = "FAIL"
BLOCKED = "BLOCKED"
INTERRUPTED = 130
PROGRAM_SECONDS = 120.0
KEY_READ_SECONDS = 30.0
GOLDEN_VERSION = "0"


@dataclass(frozen=True)
class LabTarget(EnrolledDevice):
    """A reviewed board outside the enrolled pair, with the live port found by its serial."""

    port_path: str


def sha(data: bytes) -> str:
    """Compute a content digest for approval and readback evidence."""
    return hashlib.sha256(data).hexdigest()


def digest(record: dict[str, Any]) -> str:
    """Bind approval to canonical plan content."""
    return sha(json.dumps(record, sort_keys=True, separators=(",", ":")).encode())


def active_version(flash: bytes, images: Mapping[int, bytes], start: int) -> int | None:
    """Return the version whose approved image equals the flash readback, if any."""
    return next(
        (
            version
            for version, image in images.items()
            if flash[start : start + len(image)] == image
        ),
        None,
    )


def verified_artifacts(folder: Path = ARTIFACTS) -> tuple[dict[str, Any], str]:
    """Return the manifest and its digest after every listed artifact hashes correctly."""
    manifest_bytes = (folder / "manifest.json").read_bytes()
    manifest: dict[str, Any] = json.loads(manifest_bytes)
    if manifest["schema_version"] != MANIFEST_SCHEMA:
        msg = "unsupported FOTA artifact manifest"
        raise ValueError(msg)
    for row in [
        manifest["boot"],
        *manifest["applications"].values(),
        manifest["sender"],
    ]:
        for entry in row["files"].values():
            name = Path(entry["file"])
            if name.name != str(name) or sha((folder / name).read_bytes()) != entry["sha256"]:
                msg = f"artifact mismatch: {name}"
                raise ValueError(msg)
    return manifest, sha(manifest_bytes)


def _require_offline(emit: Emit, manifest_hash: str) -> None:
    result = gate.offline_result(lambda: verified_artifacts()[1], emit)
    if not result.passed or result.manifest_sha256 != manifest_hash:
        reasons = ", ".join(result.failed) or "artifact digest differs from the approved plan"
        msg = f"offline validation must pass against this artifact manifest: {reasons}"
        raise ValueError(msg)


def note(emit: Emit, name: str, record: dict[str, Any]) -> None:
    """Print a record as labeled indented lines."""
    for line in json.dumps(record, indent=2).splitlines():
        emit(name, "note", line)


def _target_fuses(legacy: bytes, config: dict[str, Any]) -> bytes:
    fuses = bytearray(legacy)
    boot = config["fota"]["bootloader"]
    offsets = config["fuses"]
    fuses[offsets["codesize_offset"]] = boot["code_pages"]
    fuses[offsets["bootsize_offset"]] = boot["boot_pages"]
    return bytes(fuses)


def exact_hex(
    row: dict[str, Any], limits: tuple[int, int], folder: Path = ARTIFACTS
) -> tuple[Path, bytes]:
    """Return an approved HEX path and its page-rounded bytes for the approved region."""
    start, end = limits
    entry = row["files"]["hex"]
    path = folder / entry["file"]
    data = path.read_bytes()
    payload = parse_intel_hex(data.decode("ascii"))
    if (
        sha(data) != entry["sha256"]
        or not payload
        or min(payload) != start
        or max(payload) >= end
        or start % SECTOR_BYTES
        or end % SECTOR_BYTES
    ):
        msg = "HEX or page-rounded write scope disagrees with the approved region"
        raise ValueError(msg)
    return path, normalize_ihex_region(data.decode("ascii"), start, end)


def _page_args(path: Path, start: int, end: int) -> list[str]:
    return [
        "-T",
        f"erase flash {start:#x} {end - start:#x}",
        "-U",
        f"flash:w:{path}:i",
        "-U",
        f"flash:v:{path}:i",
    ]


def _program(emit: Emit, name: str, argv: list[str], stdin: bytes | None = None) -> None:
    result = commands.run_command(Command(name, argv, PROGRAM_SECONDS, stdin=stdin), emit)
    if avrdude.failed(result):
        msg = f"{name} failed"
        raise OSError(msg)


def require_baseline(
    snapshot: Snapshot, baseline: Mapping[str, str], span: tuple[int, int]
) -> None:
    """Halt unless the board equals the backed-up state everywhere except the pages to write."""
    first, end = span
    observed = {
        OUTSIDE: hashlib.sha256(snapshot.flash[:first] + snapshot.flash[end:]).hexdigest(),
        **{
            name: hashlib.sha256(getattr(snapshot, name)).hexdigest()
            for name in ("eeprom", "fuses", "lock", "sernum", "signature")
        },
    }
    if snapshot.usersig:
        observed["usersig"] = hashlib.sha256(snapshot.usersig).hexdigest()
    for name, value in observed.items():
        if value != baseline[name]:
            msg = f"{name} differs from the approved baseline; no write permitted"
            raise ValueError(msg)


def program_range(  # noqa: PLR0913 -- explicit alternate target for the standalone lab
    emit: Emit,
    role: str,
    row: dict[str, Any],
    label: str,
    folder: Path = ARTIFACTS,
    *,
    target: LabTarget | None = None,
) -> None:
    """Program ``role`` page-scoped from the row's HEX; verify readback and preservation."""
    start, end = row["write_range"]
    if start != 0 or end > row["flash_region"][1]:
        msg = f"{role} write span exceeds its approved Flash region"
        raise ValueError(msg)
    path, expected = exact_hex(row, (start, end), folder)

    def snapshot(phase: str) -> Snapshot:
        if target is None:
            return read_snapshot(emit, role, expected_fuses=enrolled_fuses(role), label=phase)
        memories = (*avrdude.SIZES, "usersig")
        observed = Snapshot(
            **avrdude.read_memories(emit, role, memories, phase, port=target.port_path)
        )
        if (
            observed.signature != avrdude.SIGNATURE
            or observed.sernum != target.serial_number
            or observed.fuses != target.fuses
            or observed.lock != avrdude.UNLOCKED
        ):
            msg = "lab target identity, fuses or lock bits differ from the reviewed device"
            raise ValueError(msg)
        return observed

    before = snapshot(f"{label}-before")
    if BASELINE in row:
        require_baseline(before, row[BASELINE], (start, end))
    if before.flash[start:end] == expected:
        return
    port = target.port_path if target is not None else None
    argv = (
        programmer_args(role, port=port) + same_target_args(before) + _page_args(path, start, end)
    )
    _program(emit, f"{label}-program", argv)
    after = snapshot(f"{label}-after")
    require_preserved(before, after, start, end)
    if after.flash[start:end] != expected:
        msg = f"{role} page readback differs from the verified image"
        raise ValueError(msg)


def gateway_program(emit: Emit, row: dict[str, Any], folder: Path = ARTIFACTS) -> None:
    """Program the Gateway page-scoped from the row's HEX."""
    program_range(emit, "gateway", row, "gateway", folder)


def gateway_flash_plan(row: dict[str, Any], serial: bytes) -> dict[str, Any]:
    """Describe the exact Gateway write an approval covers."""
    return {
        "operation": "flash-gateway",
        "build_id": row["build_id"],
        "hex_sha256": row["files"]["hex"]["sha256"],
        "write_range": row["write_range"],
        "gateway_serial": serial.hex(),
    }


def flash_gateway(
    emit: Emit,
    row: dict[str, Any],
    serial: bytes,
    approval: str | None,
    folder: Path = ARTIFACTS,
) -> None:
    """Program the enrolled Gateway only under the exact digest of this plan."""
    authorize(approval, gateway_flash_plan(row, serial))
    gateway_program(emit, row, folder)


def _sd_open(path: Path, *, write: bool) -> tuple[BinaryIO, int]:
    fd = os.open(path, (os.O_RDWR | os.O_EXCL) if write else os.O_RDONLY)
    stream = cast("BinaryIO", os.fdopen(fd, "r+b" if write else "rb", buffering=0))
    try:
        if not stat.S_ISBLK(os.fstat(fd).st_mode):
            msg = "SD provisioning requires the whole block device"
            raise ValueError(msg)
        device = os.fstat(fd).st_rdev
        if (
            Path("/sys/dev/block") / f"{os.major(device)}:{os.minor(device)}" / "partition"
        ).exists():
            msg = "SD provisioning requires the card device rather than an individual partition"
            raise ValueError(msg)
        sector = struct.unpack("<I", fcntl.ioctl(fd, BLKSSZGET, b"\0" * 4))[0]
        capacity = struct.unpack("<Q", fcntl.ioctl(fd, BLKGETSIZE64, b"\0" * 8))[0]
        if sector != SECTOR_BYTES or capacity % SECTOR_BYTES:
            msg = "SD block device does not use 512-byte sectors"
            raise ValueError(msg)
        return stream, capacity // sector
    except BaseException:
        stream.close()
        raise


def _read_at(stream: BinaryIO, start: int, size: int) -> bytes:
    stream.seek(start)
    data = stream.read(size)
    if len(data) != size:
        msg = "short SD readback"
        raise OSError(msg)
    return data


def _key_file(path: Path) -> bytes:
    if path.stat().st_mode & 0o077:
        msg = "the FOTA key file must have owner-only permissions"
        raise ValueError(msg)
    key = path.read_bytes()
    if len(key) != KEY_BYTES or key in (b"\x00" * KEY_BYTES, b"\xff" * KEY_BYTES):
        msg = "missing or erased FOTA key"
        raise ValueError(msg)
    return key


def _read_userrow(emit: Emit, role: str, snapshot: Snapshot) -> bytes:
    argv = [*programmer_args(role), *same_target_args(snapshot), "-U", "usersig:r:-:r"]
    command = Command(f"{role}-userrow", argv, KEY_READ_SECONDS, binary_stdout=True)
    result = commands.run_command(command, emit)
    if avrdude.failed(result):
        msg = f"{role} USERROW read failed"
        raise OSError(msg)
    return result.stdout


def userrow_actions(rows: Mapping[str, bytes], key: bytes) -> list[str]:
    """Return the roles whose erased USERROW must receive ``key``; any other content blocks."""
    erased = b"\xff" * KEY_BYTES
    actions = []
    for role, row in rows.items():
        if row == erased:
            actions.append(role)
        elif row != key:
            msg = f"{role} USERROW holds a different key; refusing to overwrite it"
            raise ValueError(msg)
    return actions


def _write_userrows(
    emit: Emit, key: bytes, snapshots: Mapping[str, Snapshot], roles: list[str]
) -> None:
    for role in roles:
        argv = [*programmer_args(role), *same_target_args(snapshots[role]), "-U", "usersig:w:-:r"]
        _program(emit, f"{role}-userrow-write", argv, stdin=key)
        after = read_snapshot(
            emit, role, expected_fuses=snapshots[role].fuses, label=f"{role}-userrow-after"
        )
        require_preserved(snapshots[role], after, 0, 0)
    for role, snapshot in snapshots.items():
        if _read_userrow(emit, role, snapshot) != key:
            msg = f"{role} USERROW does not match the provisioning key"
            raise ValueError(msg)


def _receipt_rows(manifest: dict[str, Any], config: dict[str, Any], key: bytes) -> list[bytes]:
    apps = manifest["applications"]
    golden = (ARTIFACTS / apps["0"]["files"]["bin"]["file"]).read_bytes()
    control = config["fota"]["control"]
    recovery_key = golden_key(key, control["device"], control["key_version"])
    return [golden + b"\xff" * (-len(golden) % SECTOR_BYTES), image_header(golden, recovery_key, 0)]


def _provision_sd(path: Path, config: dict[str, Any], desired: list[bytes]) -> list[dict[str, Any]]:
    stream, capacity = _sd_open(path, write=False)
    with stream:
        try:
            base = inspect_sd(stream, capacity, config)
        except ValueError as exc:
            raise PermissionError(f"SD preflight blocked: {exc}") from exc
        storage = config["fota"]["storage"]
        rows = []
        for offset, data in zip(
            (base + storage["golden_base_offset"], golden_header_offset(stream, capacity, config)),
            desired,
            strict=True,
        ):
            before = _read_at(stream, offset, len(data))
            rows.append(
                {
                    "start": offset,
                    "end": offset + len(data),
                    "sha256_before": sha(before),
                    "sha256": sha(data),
                }
            )
    return rows


def _write_sd(
    path: Path, config: dict[str, Any], rows: list[dict[str, Any]], desired: list[bytes]
) -> None:
    stream, capacity = _sd_open(path, write=True)
    with stream:
        base = inspect_sd(stream, capacity, config)
        storage = config["fota"]["storage"]
        offsets = (
            base + storage["golden_base_offset"],
            golden_header_offset(stream, capacity, config),
        )
        for row, offset, data in zip(rows, offsets, desired, strict=True):
            if (
                row["start"] != offset
                or row["end"] - row["start"] != len(data)
                or sha(_read_at(stream, row["start"], len(data))) != row["sha256_before"]
            ):
                msg = "SD layout or approved old bytes changed"
                raise ValueError(msg)
        for row, data in zip(rows, desired, strict=True):
            if row["sha256_before"] != row["sha256"]:
                stream.seek(row["start"])
                if stream.write(data) != len(data):
                    msg = "short SD provisioning write"
                    raise OSError(msg)
        stream.flush()
        os.fsync(stream.fileno())
        if any(
            _read_at(stream, row["start"], len(data)) != data
            for row, data in zip(rows, desired, strict=True)
        ):
            msg = "SD provisioning readback differs"
            raise ValueError(msg)


def authorize(approval: str | None, plan: dict[str, Any]) -> None:
    """Require the approval digest of exactly this plan."""
    if approval != digest(plan):
        msg = "authorization digest does not match the current exact write plan"
        raise PermissionError(msg)


BASELINE = "baseline"
OUTSIDE = "flash_outside"
SESSION_SCOPE = ("read-only diagnostics", "target reset", "UPDI monitoring")


def session_plan(serials: Mapping[str, str]) -> dict[str, Any]:
    """Describe the bounded session approval: these boards, diagnostics only, no write, no RF."""
    return {"serials": dict(serials), "scope": list(SESSION_SCOPE), "writes": [], "rf": False}


def authorize_session(
    approval: str | None, plan: dict[str, Any], serials: Mapping[str, str]
) -> None:
    """Accept the session digest for a plan without writes, else require the plan's own digest."""
    if not plan.get("writes") and approval == digest(session_plan(serials)):
        return
    authorize(approval, plan)


def _provision(
    emit: Emit,
    args: argparse.Namespace,
    manifest: dict[str, Any],
    config: dict[str, Any],
) -> None:
    if args.sd_device is None or args.key_file is None:
        msg = "provisioning requires the SD block device and an owner-only key file"
        raise ValueError(msg)
    key = _key_file(args.key_file)
    desired = _receipt_rows(manifest, config, key)
    before = read_snapshot(
        emit, "receiver", expected_fuses=enrolled_fuses("receiver"), label="tracker-before"
    )
    gateway = read_snapshot(
        emit, "gateway", expected_fuses=enrolled_fuses("gateway"), label="gateway-before"
    )
    snapshots = {"receiver": before, "gateway": gateway}
    userrows = {role: _read_userrow(emit, role, snap) for role, snap in snapshots.items()}
    key_writes = userrow_actions(userrows, key)
    if before.eeprom != b"\xff" * len(before.eeprom):
        msg = "initial V1 provisioning requires an erased Tracker journal"
        raise ValueError(msg)
    boot = manifest["boot"]
    app = manifest["applications"]["1"]
    boot_span = (0, int(config["fota"]["bootloader"]["app_start"]))
    app_span = tuple(app["write_range"])
    boot_hex, boot_bytes = exact_hex(boot, boot_span)
    app_hex, app_bytes = exact_hex(app, app_span)
    factory = (ARTIFACTS / app["files"]["bin"]["file"]).read_bytes()
    journal = receiver_eeprom(image_header(factory, key, 1), desired[1], config)
    fuses = _target_fuses(before.fuses, config)
    changes = {
        str(index): value for index, value in enumerate(fuses) if before.fuses[index] != value
    }
    sd_device = args.sd_device.resolve(strict=True)
    rows = _provision_sd(sd_device, config, desired)
    plan = {
        "manifest_sha256": digest(manifest),
        "tracker_serial": before.sernum.hex(),
        "mcu_before_sha256": {name: sha(data) for name, data in asdict(before).items()},
        "boot": list(boot_span),
        "appcode": list(app_span),
        "expected_fuses": fuses.hex(),
        "fuse_writes": changes,
        "sd_device": str(sd_device),
        "sd_writes": rows,
        "eeprom_write": {"range": [0, len(journal)], "sha256": sha(journal)},
        "userrow_writes": {role: sha(key) for role in key_writes},
    }
    note(emit, "provision-plan", plan)
    if args.mode == PREPARE_PROVISION:
        emit("hil", "stdout", f"Approval digest {digest(plan)}")
        return
    authorize(args.approval, plan)
    _write_sd(sd_device, config, rows, desired)
    argv = programmer_args("receiver") + same_target_args(before)
    for path, data, (start, end) in (
        (boot_hex, boot_bytes, boot_span),
        (app_hex, app_bytes, app_span),
    ):
        if before.flash[start:end] != data:
            argv += _page_args(path, start, end)
    argv += ["-U", "eeprom:w:-:r"]
    for index, value in changes.items():
        argv += ["-U", f"fuse{index}:w:{value:#04x}:m"]
    _program(emit, "tracker-provision", argv, stdin=journal)
    after = read_snapshot(emit, "receiver", expected_fuses=fuses, label="tracker-after")
    require_preserved(replace(before, fuses=fuses, eeprom=journal), after, 0, app_span[1])
    _write_userrows(emit, key, {**snapshots, "receiver": after}, key_writes)
    if after.flash[: app_span[1]] != boot_bytes + app_bytes:
        msg = "Tracker BOOT or APPCODE disagrees with the approved readback"
        raise ValueError(msg)
    emit("hil", "stdout", "PASS provisioning verified by readback")


Oracle = TransferOracle | BootOracle


def inspect_board_sd() -> list[tuple[str, str]]:
    """Validate the card's canonical layout through the Receiver's own SD driver (read-only)."""
    config = fota_config.load(CONFIG)
    with open_card(board_discovery.port_for(DeviceRole.TRACKER)) as card:
        card.seek(0)
        mbr = card.read(SECTOR_BYTES)
        rows = [
            ("INFO", f"sectors={card.sectors}"),
            ("INFO", f"MBR signature {mbr[510:].hex()} table {mbr[446:510].hex()}"),
        ]
        base = inspect_sd(card, card.sectors, config)
        rows.append(("PASS", f"canonical layout, raw partition at byte {base}"))
        rows.append(
            ("PASS", f"GOLDEN.HDR at byte {golden_header_offset(card, card.sectors, config)}")
        )
    return rows


def provision_gateway(emit: Emit, args: argparse.Namespace) -> None:
    """Write the lab key into the enrolled Gateway's erased USERROW; nothing else is touched."""
    key = _key_file(args.key_file)
    before = read_snapshot(
        emit, "gateway", expected_fuses=enrolled_fuses("gateway"), label="gateway-before"
    )
    row = _read_userrow(emit, "gateway", before)
    writes = userrow_actions({"gateway": row}, key)
    plan = {
        "operation": "provision-gateway",
        "gateway_serial": before.sernum.hex(),
        "mcu_before_sha256": {name: sha(data) for name, data in asdict(before).items()},
        "userrow_writes": {role: sha(key) for role in writes},
    }
    note(emit, "provision-gateway-plan", plan)
    if args.mode == PREPARE_PROVISION:
        emit("hil", "stdout", f"Approval digest {digest(plan)}")
        return
    authorize(args.approval, plan)
    if writes:
        _write_userrows(emit, key, {"gateway": before}, writes)
    emit("hil", "stdout", "PASS Gateway USERROW verified by readback")


def execute(emit: Emit, args: argparse.Namespace) -> tuple[str, str]:
    """Run one operator mode and return its status and reason."""
    manifest, manifest_hash = verified_artifacts()
    attached = board_discovery.live().ports
    missing = [name for name, role in board_discovery.LEGACY_ROLES.items() if role not in attached]
    if missing or not args.bench_ready:
        return "BLOCKED", "requires both enrolled idle adapters and the verified 915 MHz bench"
    with (ARTIFACTS / "manifest.json").open("rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if board_discovery.check_port_owners(emit):
            return "BLOCKED", "an enrolled adapter is already owned"
        _require_offline(emit, manifest_hash)
        _provision(emit, args, manifest, fota_config.load(CONFIG))
    return "PASS", args.mode


def main() -> int:
    """Print dry-run or live evidence to the terminal, including partial runs."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "mode",
        nargs="?",
        default="prepare-provision",
        choices=("prepare-provision", "provision"),
    )
    parser.add_argument("--bench-ready", action="store_true")
    parser.add_argument("--approval")
    parser.add_argument("--sd-device", type=Path)
    parser.add_argument("--key-file", type=Path)
    args = parser.parse_args()
    try:
        status, reason = execute(commands.terminal_emit, args)
    except KeyboardInterrupt:
        print("INTERRUPTED operator run; check any active session", flush=True)
        return INTERRUPTED
    except (FileNotFoundError, PermissionError, BlockingIOError) as exc:
        status, reason = "BLOCKED", str(exc)
    except (OSError, ValueError, KeyError) as exc:
        status, reason = "FAIL", str(exc)
    print(f"{status} {reason}", flush=True)
    return 0 if status == SUCCEEDED else (2 if status == BLOCKED else 1)


if __name__ == "__main__":
    raise SystemExit(main())
