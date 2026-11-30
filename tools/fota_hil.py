"""Run the enrolled AVR FOTA campaign, with a no-I/O dry run by default."""

import argparse
import fcntl
import hashlib
import json
import os
import stat
import struct
import time
from collections.abc import Mapping
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any, BinaryIO, cast

from tools.adapters import avrdude, commands
from tools.adapters.avrdude import (
    Snapshot,
    enrolled_fuses,
    programmer_args,
    read_snapshot,
    require_preserved,
    same_target_args,
)
from tools.adapters.capture import Capture
from tools.adapters.commands import Command, Emit
from tools.contract.loader import load_contract
from tools.contract.schema import Contract
from tools.device_detection.evidence import DeviceRole
from tools.device_detection.firmware_events import CapturedLine, parse_fota
from tools.device_detection.firmware_identity import normalize_ihex_region
from tools.device_detection.hardware_registry import (
    EnrolledDevice,
    hardware_ports,
    load_hardware_registry,
)
from tools.firmware.adapters.intel_hex import parse_intel_hex
from tools.firmware.artifacts import ARTIFACTS, CONFIG, MANIFEST_SCHEMA
from tools.firmware.domain import ValidatedFirmware
from tools.fota_media import (
    KEY_BYTES,
    SECTOR_BYTES,
    golden_header_offset,
    golden_key,
    image_header,
    inspect_sd,
    receiver_eeprom,
)
from tools.fota_metrics import StreamingMetrics, led_observations
from tools.fota_oracle import BootOracle, Status, TransferOracle
from tools.generation import protocol as fota_config
from tools.quality import gate

BLKGETSIZE64 = 0x80081272
BLKSSZGET = 0x1268
BOOT_TIMEOUT = 45.0
CMD_START = "F"
DRY_RUN = "dry-run"
PREPARE_PROVISION = "prepare-provision"
RUN = "run"
SUCCEEDED = "PASS"
FAIL = "FAIL"
BLOCKED = "BLOCKED"
INTERRUPTED = 130
PROGRAM_SECONDS = 120.0
KEY_READ_SECONDS = 30.0
GOLDEN_VERSION = "0"
DEFAULT_SCENARIOS = ("E2E-01",)


def sha(data: bytes) -> str:
    """Compute a content digest for approval and readback evidence."""
    return hashlib.sha256(data).hexdigest()


def digest(record: dict[str, Any]) -> str:
    """Bind approval to canonical plan content."""
    return sha(json.dumps(record, sort_keys=True, separators=(",", ":")).encode())


def campaign(manifest: dict[str, Any], active: int = 1) -> range:
    """Return the versions still to install above ``active``, up to the built Sender set."""
    return range(active + 1, max(map(int, manifest["senders"])) + 1)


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
        *manifest["senders"].values(),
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


def _show(line: CapturedLine) -> None:
    commands.terminal_emit(line.role.value.lower(), line.stream.value, line.text)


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
    target: EnrolledDevice | None = None,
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


def gateway_program(
    emit: Emit, row: dict[str, Any], version: int, folder: Path = ARTIFACTS
) -> None:
    """Program the Gateway page-scoped from the row's HEX."""
    program_range(emit, "gateway", row, f"gateway-v{version}", folder)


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


@dataclass(frozen=True)
class RunRequest:
    """The scenario selection an approval covers."""

    scenario_ids: tuple[str, ...]
    repeat: int = 1
    seed: int = 0


def build_plan(
    manifest: dict[str, Any],
    manifest_hash: str,
    serials: dict[str, str],
    request: RunRequest,
) -> dict[str, Any]:
    """Describe every device, image, write, reset and RF action an approval covers."""
    senders = sorted(manifest["senders"].items(), key=lambda item: int(item[0]))
    return {
        "manifest_sha256": manifest_hash,
        "serials": serials,
        "scenarios": list(request.scenario_ids),
        "repeat": request.repeat,
        "seed": request.seed,
        "rf_mhz": 915,
        "writes": [
            {
                "role": "gateway",
                "version": int(version),
                "start": row["write_range"][0],
                "end": row["write_range"][1],
                "sha256": row["files"]["hex"]["sha256"],
            }
            for version, row in senders
        ],
        "resets": ["receiver: one authorized UPDI reset per boot observation"],
        "rf_operations": [
            f"gateway FOTA trigger installing version {version}" for version, _ in senders
        ],
    }


def _scenarios(args: argparse.Namespace) -> tuple[str, ...]:
    return cast("tuple[str, ...]", getattr(args, "scenarios", DEFAULT_SCENARIOS))


def hil_plan(
    manifest: dict[str, Any], manifest_hash: str, scenario_ids: tuple[str, ...] = DEFAULT_SCENARIOS
) -> dict[str, Any]:
    """Build the approval plan of the enrolled bench for ``scenario_ids``."""
    serials = {
        role.value: item.serial_number.hex() for role, item in load_hardware_registry().items()
    }
    return build_plan(manifest, manifest_hash, serials, RunRequest(scenario_ids))


def _verify_installed(snapshot: Snapshot, manifest: dict[str, Any], version: int) -> dict[str, Any]:
    row = manifest["applications"][str(version)]
    for image, limits in (
        (manifest["boot"], (0, row["flash_region"][0])),
        (row, tuple(row["write_range"])),
    ):
        _, expected = exact_hex(image, limits)
        if snapshot.flash[limits[0] : limits[1]] != expected:
            msg = f"Tracker V{version} BOOT or APPCODE readback mismatch"
            raise ValueError(msg)
    return {
        "status": "PASS",
        "appcode_sha256": sha(expected),
        "flash_sha256": sha(snapshot.flash),
    }


def _check_tracker(
    emit: Emit,
    manifest: dict[str, Any],
    fuses: bytes,
    version: int,
) -> dict[str, Any]:
    snapshot = read_snapshot(
        emit, "receiver", expected_fuses=fuses, label=f"tracker-v{version}-readback"
    )
    return _verify_installed(snapshot, manifest, version)


def verify_external(
    snapshot: Snapshot, baseline: Snapshot, firmware: ValidatedFirmware, contract: Contract
) -> None:
    """Require the external image in APPCODE and BOOT, fuses, lock and identity unchanged."""
    region = contract.receiver.app_region
    if snapshot.flash[region.start : region.end] != firmware.image.region_bytes(region):
        msg = "Tracker APPCODE readback differs from the external image"
        raise ValueError(msg)
    if snapshot.flash[: region.start] != baseline.flash[: region.start]:
        msg = "Tracker BOOT changed during the external install"
        raise ValueError(msg)
    for name in ("signature", "sernum", "fuses", "lock"):
        if getattr(snapshot, name) != getattr(baseline, name):
            msg = f"Tracker {name} changed during the external install"
            raise ValueError(msg)


def installed_version(snapshot: Snapshot, manifest: dict[str, Any]) -> int:
    """Return the approved application version the Receiver APPCODE readback equals."""
    rows = {
        int(version): row
        for version, row in manifest["applications"].items()
        if version != GOLDEN_VERSION
    }
    images = {
        version: exact_hex(row, tuple(row["write_range"]))[1] for version, row in rows.items()
    }
    start = next(iter(rows.values()))["write_range"][0]
    version = active_version(snapshot.flash, images, start)
    if version is None:
        msg = "Tracker APPCODE matches no approved application image"
        raise PermissionError(msg)
    return version


Oracle = TransferOracle | BootOracle


class _Observer:
    """Render each captured line and feed the live oracles and metrics."""

    def __init__(self) -> None:
        self.oracles: list[Oracle] = []
        self.metrics = StreamingMetrics()

    def __call__(self, line: CapturedLine) -> None:
        _show(line)
        event = parse_fota(line)
        if event is None:
            return
        self.metrics.observe(event)
        for oracle in self.oracles:
            oracle.observe(event)


def _await(capture: Capture, oracle: Oracle, timeout: float) -> None:
    capture.wait(lambda: oracle.status is not Status.PENDING, timeout)
    if oracle.status is Status.FAILED:
        raise ValueError(oracle.reason or "evidence chain rejected")
    if oracle.status is Status.PENDING:
        msg = "the evidence chain did not complete before its deadline"
        raise TimeoutError(msg)


def _boot_after_reset(
    capture: Capture, observer: _Observer, build_id: str, session: int | None
) -> None:
    oracle = BootOracle(build_id, session, capture.generations["receiver"] + 1)
    observer.oracles.append(oracle)
    try:
        capture.connect("receiver", reset=True)
        _await(capture, oracle, BOOT_TIMEOUT)
    finally:
        observer.oracles.remove(oracle)


def _transfer(
    capture: Capture,
    observer: _Observer,
    sender_build: str,
    receiver_build: str,
    timeout: float,
) -> tuple[int, float]:
    capture.connect("gateway")
    since = capture.send("gateway", "?")
    ready = f"[GATEWAY] FOTA_READY {sender_build}"
    if not capture.wait(lambda: ready in capture.fresh_lines("gateway", since), BOOT_TIMEOUT):
        msg = "Gateway is unprovisioned, already armed, or has an unresolved session"
        raise TimeoutError(msg)
    oracle = TransferOracle(
        receiver_build, capture.generations["gateway"], capture.generations["receiver"]
    )
    observer.oracles.append(oracle)
    started = time.monotonic()
    try:
        capture.send("gateway", CMD_START)
        _await(capture, oracle, timeout)
    finally:
        observer.oracles.remove(oracle)
    return cast("int", oracle.session), time.monotonic() - started


def _tracker_preflight(
    capture: Capture, observer: _Observer, apps: dict[str, Any], active: int
) -> None:
    try:
        _boot_after_reset(
            capture, observer, apps[str(active)]["build_id"], 1 if active == 1 else None
        )
    except (OSError, ValueError) as exc:
        msg = f"Tracker V{active} did not boot with a validated shared SD layout and readiness"
        raise PermissionError(msg) from exc
    since = capture.send("receiver", "G")
    golden_crc = apps["0"]["files"]["bin"]["crc32"].upper()
    golden = f"[RECEIVER] FOTA_GOLDEN_OK {golden_crc}"
    if not capture.wait(lambda: golden in capture.fresh_lines("receiver", since), BOOT_TIMEOUT):
        msg = "Tracker could not authenticate the provisioned Golden image on its shared card"
        raise PermissionError(msg)


def _campaign_timeout(config: dict[str, Any]) -> float:
    timing = config["fota"]["timing"]
    chunk = config["protocol"]["chunk_size"]
    fragments = config["fota"]["storage"]["max_firmware_bytes"] // chunk
    budget_ms = timing["result_ms"] + timing["start_timeout_ms"]
    budget_ms += fragments * (timing["slot_ms"] + timing["ack_window_ms"]) * 3
    return float(budget_ms) / 1000


def _baseline(emit: Emit, manifest: dict[str, Any], fuses: bytes) -> tuple[Snapshot, int]:
    try:
        snapshot = read_snapshot(emit, "receiver", expected_fuses=fuses, label="tracker-baseline")
        active = installed_version(snapshot, manifest)
        _verify_installed(snapshot, manifest, active)
    except (OSError, ValueError) as exc:
        raise PermissionError(f"initial Tracker readback blocked: {exc}") from exc
    emit("hil", "stdout", f"Tracker active version from readback: {active}")
    return snapshot, active


def _run(
    emit: Emit,
    args: argparse.Namespace,
    manifest: dict[str, Any],
    manifest_hash: str,
    config: dict[str, Any],
) -> None:
    authorize(args.approval, hil_plan(manifest, manifest_hash, _scenarios(args)))
    apps = manifest["applications"]
    gateways = manifest["senders"]
    if any(str(target) not in apps or str(target) not in gateways for target in campaign(manifest)):
        msg = "campaign builds must cover every Receiver and Sender version"
        raise ValueError(msg)
    enrolled = load_hardware_registry()[DeviceRole.TRACKER]
    fuses = _target_fuses(enrolled.fuses, config)
    _, active = _baseline(emit, manifest, fuses)
    targets = campaign(manifest, active)
    if not targets:
        msg = f"Tracker already runs V{active}; build a longer campaign with mise run build"
        raise PermissionError(msg)
    timeout = _campaign_timeout(config)
    chunk = config["protocol"]["chunk_size"]
    observer = _Observer()
    capture = Capture(commands.enrolled_ports(), observer)
    try:
        _tracker_preflight(capture, observer, apps, active)
        for target in targets:
            row = {"from": target - 1, "to": target, "status": "FAIL"}
            try:
                gateway, tracker = gateways[str(target)], apps[str(target)]
                gateway_program(emit, gateway, target)
                observer.metrics = StreamingMetrics()
                session, elapsed = _transfer(
                    capture, observer, gateway["build_id"], tracker["build_id"], timeout
                )
                capture.close("gateway")
                capture.close("receiver")
                page = config["flash"]["page_bytes"]
                fragments = (tracker["image_bytes"] + page - 1) // page * (page // chunk)
                row.update(
                    session=session,
                    elapsed_seconds=elapsed,
                    readback=_check_tracker(emit, manifest, fuses, target),
                    metrics=observer.metrics.snapshot(fragments).render(),
                )
                _boot_after_reset(capture, observer, tracker["build_id"], session)
                row.update(status="PASS", persistence="PASS")
            finally:
                note(emit, f"campaign-v{target}", row)
    finally:
        for role in ("gateway", "receiver"):
            capture.close(role)
    if args.led_capture is not None:
        _save_led_timing(emit, args.led_capture, apps)


@dataclass(frozen=True)
class ExternalInstall:
    """The proven starting state of one external image installation."""

    manifest: dict[str, Any]
    active: int
    baseline: Snapshot
    config: dict[str, Any]


def external_baseline(emit: Emit, expected_active: int) -> ExternalInstall:
    """Read the Receiver and require it to run ``expected_active`` with the contract layout."""
    manifest, _ = verified_artifacts()
    config = fota_config.load(CONFIG)
    fuses = _target_fuses(load_hardware_registry()[DeviceRole.TRACKER].fuses, config)
    snapshot, active = _baseline(emit, manifest, fuses)
    if active != expected_active:
        msg = f"Tracker readback is V{active}, not the planned active V{expected_active}"
        raise PermissionError(msg)
    return ExternalInstall(manifest, active, snapshot, config)


def install_external(
    emit: Emit, firmware: ValidatedFirmware, sender_build: str, context: ExternalInstall
) -> None:
    """Transfer over RF with the programmed Sender and verify the Receiver by readback."""
    build = firmware.metadata.build_id
    if build is None:
        msg = "external image has no build id; Receiver chain evidence is UNAVAILABLE"
        raise ValueError(msg)
    observer = _Observer()
    capture = Capture(commands.enrolled_ports(), observer)
    try:
        _tracker_preflight(capture, observer, context.manifest["applications"], context.active)
        timeout = _campaign_timeout(context.config)
        session, _ = _transfer(capture, observer, sender_build, build, timeout)
        for role in ("gateway", "receiver"):
            capture.close(role)
        snapshot = read_snapshot(
            emit,
            "receiver",
            expected_fuses=context.baseline.fuses,
            label="tracker-external-readback",
        )
        verify_external(snapshot, context.baseline, firmware, load_contract(commands.ROOT))
        _boot_after_reset(capture, observer, build, session)
    finally:
        for role in ("gateway", "receiver"):
            capture.close(role)


def _save_led_timing(emit: Emit, source: Path, apps: dict[str, Any]) -> None:
    measurements = {
        str(version): led_observations(
            source,
            version,
            apps[str(version)]["led_interval_ms"],
        )
        for version in range(1, len(apps))
    }
    note(emit, "led-timing", measurements)
    if any(item["idle"]["status"] == FAIL for item in measurements.values()):
        msg = "independent sensor observed idle LED timing outside tolerance"
        raise ValueError(msg)


def execute(emit: Emit, args: argparse.Namespace) -> tuple[str, str]:
    """Run one operator mode and return its status and reason."""
    manifest, manifest_hash = verified_artifacts()
    plan = hil_plan(manifest, manifest_hash, _scenarios(args))
    note(emit, "hil-plan", plan)
    missing = [role for role, port in hardware_ports().items() if not Path(port).exists()]
    if args.mode == DRY_RUN:
        emit("hil", "stdout", f"Approval digest {digest(plan)}")
        return (
            ("BLOCKED", f"missing enrolled adapters: {', '.join(missing)}")
            if missing
            else ("NOT_RUN", "dry run did not open hardware")
        )
    if missing or not args.bench_ready:
        return "BLOCKED", "requires both enrolled idle adapters and the verified 915 MHz bench"
    with (ARTIFACTS / "manifest.json").open("rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if commands.check_port_owners(emit):
            return "BLOCKED", "an enrolled adapter is already owned"
        _require_offline(emit, manifest_hash)
        config = fota_config.load(CONFIG)
        if args.mode == RUN:
            _run(emit, args, manifest, manifest_hash, config)
        else:
            _provision(emit, args, manifest, config)
    return "PASS", args.mode


def main() -> int:
    """Print dry-run or live evidence to the terminal, including partial runs."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "mode",
        nargs="?",
        default="dry-run",
        choices=("dry-run", "prepare-provision", "provision", "run"),
    )
    parser.add_argument("--bench-ready", action="store_true")
    parser.add_argument("--approval")
    parser.add_argument("--sd-device", type=Path)
    parser.add_argument("--key-file", type=Path)
    parser.add_argument("--led-capture", type=Path)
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
    if args.mode == DRY_RUN:
        return int(status == FAIL)
    return 0 if status == SUCCEEDED else (2 if status == BLOCKED else 1)


if __name__ == "__main__":
    raise SystemExit(main())
