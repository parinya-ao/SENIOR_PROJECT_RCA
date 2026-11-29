"""Run the enrolled AVR FOTA campaign, with a no-I/O dry run by default."""

import argparse
import fcntl
import hashlib
import json
import os
import re
import stat
import struct
import subprocess
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, BinaryIO, cast

from tools.adapters import proof as rf_proof
from tools.adapters.avrdude import AVRDUDE, AVRDUDE_CONF, read_snapshot, require_preserved
from tools.adapters.capture import Capture
from tools.firmware.artifacts import ARTIFACTS, CONFIG, MANIFEST_SCHEMA
from tools.generation import protocol as fota_config
from tools.device_detection.evidence import DeviceRole
from tools.device_detection.firmware_identity import normalize_ihex_region, parse_ihex_image
from tools.device_detection.hardware_registry import hardware_ports, load_hardware_registry
from tools.fota_media import (
    KEY_BYTES,
    golden_header_offset,
    receiver_eeprom,
    SECTOR_BYTES,
    golden_key,
    image_header,
    inspect_sd,
)
from tools.fota_metrics import led_observations, radio_observations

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
FAIL_MARKER = "FOTA_FAILED "
SESSION_MARKER = re.compile(r"\[GATEWAY\] FOTA_(START|SUCCESS|FAILED) ([0-9A-F]{8})")


def sha(data: bytes) -> str:
    """Compute a content digest for approval and readback evidence."""
    return hashlib.sha256(data).hexdigest()


def digest(record: dict[str, Any]) -> str:
    """Bind approval to canonical plan content."""
    return sha(json.dumps(record, sort_keys=True, separators=(",", ":")).encode())


def terminal_session(lines: list[str]) -> int | None:
    """Return the one started session with a matching authenticated terminal result."""
    events = [match.groups() for line in lines if (match := SESSION_MARKER.fullmatch(line))]
    if [event[0] for event in events] != ["START", "SUCCESS"]:
        return None
    return (int(events[0][1], 16) or None) if events[0][1] == events[1][1] else None


def campaign(manifest: dict[str, Any]) -> range:
    """Return the installed versions the built artifact set covers, from 2 upward."""
    return range(2, max(map(int, manifest["senders"])) + 1)


def tracker_ready(lines: list[str], build_id: str, session: int) -> bool:
    """Require one fresh boot, its installed session and matching readiness in order."""
    expected = [
        f"[RECEIVER] FOTA_BOOT {build_id}",
        f"[RECEIVER] FOTA_ACTIVE {session:08X}",
        f"[RECEIVER] FOTA_READY {build_id}",
    ]
    relevant = [
        line
        for line in lines
        if line.startswith(
            (
                "[RECEIVER] FOTA_BOOT ",
                "[RECEIVER] FOTA_ACTIVE ",
                "[RECEIVER] FOTA_READY ",
                "[RECEIVER] FOTA_INIT_FAILED",
            )
        )
    ]
    return relevant == expected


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


def _offline_verified(manifest_hash: str) -> None:
    report = json.loads((ARTIFACTS / "offline.json").read_text())
    if report.get("status") != SUCCEEDED or report.get("manifest_sha256") != manifest_hash:
        msg = "offline validation must pass against this artifact manifest"
        raise ValueError(msg)


def _target_fuses(legacy: bytes, config: dict[str, Any]) -> bytes:
    fuses = bytearray(legacy)
    boot = config["fota"]["bootloader"]
    offsets = config["fuses"]
    fuses[offsets["codesize_offset"]] = boot["code_pages"]
    fuses[offsets["bootsize_offset"]] = boot["boot_pages"]
    return bytes(fuses)


def _exact_hex(row: dict[str, Any], limits: tuple[int, int]) -> tuple[Path, bytes]:
    start, end = limits
    entry = row["files"]["hex"]
    path = ARTIFACTS / entry["file"]
    data = path.read_bytes()
    payload = parse_ihex_image(data.decode("ascii"))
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


def _base_programmer(role: str) -> list[str]:
    return [
        str(AVRDUDE),
        "-N",
        "-C",
        str(AVRDUDE_CONF),
        "-p",
        "avr128da28",
        "-c",
        "serialupdi",
        "-P",
        hardware_ports()[role],
        "-b",
        "115200",
        "-D",
    ]


def _page_args(path: Path, start: int, end: int) -> list[str]:
    return [
        "-T",
        f"erase flash {start:#x} {end - start:#x}",
        "-U",
        f"flash:w:{path}:i",
        "-U",
        f"flash:v:{path}:i",
    ]


def _same_target_args(proof: rf_proof.ProofRun, snapshot: str) -> list[str]:
    return [
        item
        for memory in ("sernum", "fuses")
        for item in ("-U", f"{memory}:v:{proof.run_dir / (snapshot + '-' + memory + '.bin')}:r")
    ]


def _gateway_program(proof: rf_proof.ProofRun, row: dict[str, Any], version: int) -> None:
    start, end = row["write_range"]
    if start != 0 or end > row["flash_region"][1]:
        msg = "Gateway write span exceeds its approved Flash region"
        raise ValueError(msg)
    path, expected = _exact_hex(row, (start, end))
    name = f"gateway-v{version}-before"
    before = read_snapshot(proof, name, "gateway")
    if before["flash"][start:end] == expected:
        return
    argv = (
        _base_programmer("gateway") + _same_target_args(proof, name) + _page_args(path, start, end)
    )
    if proof.command(f"gateway-v{version}-program", argv, 120)[0]:
        msg = "Gateway page programming failed"
        raise OSError(msg)
    after = read_snapshot(proof, f"gateway-v{version}-after", "gateway")
    require_preserved(before, after, start, end)
    if after["flash"][start:end] != expected:
        msg = "Gateway page readback differs from the verified artifact"
        raise ValueError(msg)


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


def _verify_keys(proof: rf_proof.ProofRun, key: bytes) -> None:
    with tempfile.TemporaryDirectory() as temporary:
        private = rf_proof.ProofRun(Path(temporary) / "key-check")
        for role, snapshot in (("receiver", "tracker-before"), ("gateway", "gateway-before")):
            path = private.run_dir / f"{role}-userrow.bin"
            command = [
                *_base_programmer(role),
                *_same_target_args(proof, snapshot),
                "-U",
                f"usersig:r:{path}:r",
            ]
            if private.command(role, command, 30)[0] or path.read_bytes() != key:
                msg = f"{role} USERROW does not match the provisioning key"
                raise ValueError(msg)


def _receipt_rows(manifest: dict[str, Any], config: dict[str, Any], key: bytes) -> list[bytes]:
    apps = manifest["applications"]
    golden = (ARTIFACTS / apps["0"]["files"]["bin"]["file"]).read_bytes()
    control = config["fota"]["control"]
    recovery_key = golden_key(key, control["device"], control["key_version"])
    return [golden + b"\xff" * (-len(golden) % SECTOR_BYTES), image_header(golden, recovery_key, 0)]


def _provision_sd(
    proof: rf_proof.ProofRun,
    path: Path,
    config: dict[str, Any],
    desired: list[bytes],
) -> list[dict[str, Any]]:
    stream, capacity = _sd_open(path, write=False)
    with stream:
        try:
            base = inspect_sd(stream, capacity, config)
        except ValueError as exc:
            raise PermissionError(f"SD preflight blocked: {exc}") from exc
        storage = config["fota"]["storage"]
        rows = []
        for index, (offset, data) in enumerate(
            zip(
                (
                    base + storage["golden_base_offset"],
                    golden_header_offset(stream, capacity, config),
                ),
                desired,
                strict=True,
            )
        ):
            start = offset
            before = _read_at(stream, start, len(data))
            backup_name = f"sd-backup-{index}.bin"
            (proof.run_dir / backup_name).write_bytes(before)
            rows.append(
                {
                    "start": start,
                    "end": start + len(data),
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


def _approve(approval: str | None, plan: dict[str, Any]) -> None:
    if approval != digest(plan):
        msg = "authorization digest does not match the current exact write plan"
        raise PermissionError(msg)


def _provision(
    proof: rf_proof.ProofRun,
    args: argparse.Namespace,
    manifest: dict[str, Any],
    manifest_hash: str,
    config: dict[str, Any],
) -> None:
    if args.sd_device is None or args.key_file is None:
        msg = "provisioning requires the SD block device and an owner-only key file"
        raise ValueError(msg)
    key = _key_file(args.key_file)
    desired = _receipt_rows(manifest, config, key)
    before = read_snapshot(proof, "tracker-before")
    read_snapshot(proof, "gateway-before", "gateway")
    _verify_keys(proof, key)
    if before["eeprom"] != b"\xff" * len(before["eeprom"]):
        msg = "initial V1 provisioning requires an erased Tracker journal"
        raise ValueError(msg)
    boot = manifest["boot"]
    app = manifest["applications"]["1"]
    boot_span = (0, int(config["fota"]["bootloader"]["app_start"]))
    app_span = tuple(app["write_range"])
    boot_hex, boot_bytes = _exact_hex(boot, boot_span)
    app_hex, app_bytes = _exact_hex(app, app_span)
    factory = (ARTIFACTS / app["files"]["bin"]["file"]).read_bytes()
    journal = receiver_eeprom(image_header(factory, key, 1), desired[1], config)
    journal_path = proof.run_dir / "receiver-eeprom-v3.bin"
    journal_path.write_bytes(journal)
    fuses = _target_fuses(before["fuses"], config)
    changes = {
        str(index): value for index, value in enumerate(fuses) if before["fuses"][index] != value
    }
    sd_device = args.sd_device.resolve(strict=True)
    rows = _provision_sd(proof, sd_device, config, desired)
    plan = {
        "manifest_sha256": manifest_hash,
        "tracker_serial": before["sernum"].hex(),
        "mcu_before_sha256": {name: sha(data) for name, data in before.items()},
        "boot": list(boot_span),
        "appcode": list(app_span),
        "expected_fuses": fuses.hex(),
        "fuse_writes": changes,
        "sd_device": str(sd_device),
        "sd_writes": rows,
        "eeprom_write": {"range": [0, len(journal)], "sha256": sha(journal)},
    }
    proof.note("provision-plan.json", json.dumps(plan, indent=2) + "\n")
    if args.mode == PREPARE_PROVISION:
        print(f"Provisioning plan {proof.run_dir / 'provision-plan.json'}")
        print(f"Approval digest {digest(plan)}")
        return
    _approve(args.approval, plan)
    _write_sd(sd_device, config, rows, desired)
    argv = _base_programmer("receiver") + _same_target_args(proof, "tracker-before")
    for path, data, (start, end) in (
        (boot_hex, boot_bytes, boot_span),
        (app_hex, app_bytes, app_span),
    ):
        if before["flash"][start:end] != data:
            argv += _page_args(path, start, end)
    argv += ["-U", f"eeprom:w:{journal_path}:r"]
    for index, value in changes.items():
        argv += ["-U", f"fuse{index}:w:{value:#04x}:m"]
    if proof.command("tracker-provision", argv, 120)[0]:
        msg = "Tracker provisioning failed"
        raise OSError(msg)
    after = read_snapshot(proof, "tracker-after", reviewed_fuses=fuses)
    require_preserved(before | {"fuses": fuses, "eeprom": journal}, after, 0, app_span[1])
    if after["flash"][: app_span[1]] != boot_bytes + app_bytes:
        msg = "Tracker BOOT or APPCODE disagrees with the approved readback"
        raise ValueError(msg)
    receipt = plan | {
        "status": "PASS",
        "approval": digest(plan),
        "mcu_after_sha256": {name: sha(data) for name, data in after.items()},
    }
    proof.note("provision-receipt.json", json.dumps(receipt, indent=2) + "\n")


def _hil_plan(manifest: dict[str, Any], manifest_hash: str) -> dict[str, Any]:
    registry = load_hardware_registry()
    return {
        "manifest_sha256": manifest_hash,
        "serials": {role.value: item.serial_number.hex() for role, item in registry.items()},
        "rf_mhz": 915,
        "authorized_resets": "one initial Tracker reset and one per completed campaign",
        "campaigns": [
            {
                "from": target - 1,
                "to": target,
                "gateway": manifest["senders"].get(str(target)),
                "tracker": manifest["applications"].get(str(target)),
            }
            for target in campaign(manifest)
        ],
    }


def _check_tracker(
    proof: rf_proof.ProofRun,
    manifest: dict[str, Any],
    fuses: bytes,
    version: int,
) -> dict[str, Any]:
    row = manifest["applications"][str(version)]
    snapshot = read_snapshot(proof, f"tracker-v{version}-readback", reviewed_fuses=fuses)
    for image, limits in (
        (manifest["boot"], (0, row["flash_region"][0])),
        (row, tuple(row["write_range"])),
    ):
        _, expected = _exact_hex(image, limits)
        if snapshot["flash"][limits[0] : limits[1]] != expected:
            msg = f"Tracker V{version} BOOT or APPCODE readback mismatch"
            raise ValueError(msg)
    return {
        "status": "PASS",
        "appcode_sha256": sha(expected),
        "flash_sha256": sha(snapshot["flash"]),
    }


def _wait_ready(capture: Capture, since: int, row: dict[str, Any], session: int) -> None:
    if not capture.wait(
        lambda: tracker_ready(capture.fresh_lines("receiver", since), row["build_id"], session),
        BOOT_TIMEOUT,
    ):
        msg = "fresh matching Tracker boot, active session and FOTA readiness timed out"
        raise TimeoutError(msg)


def _transfer(
    capture: Capture,
    gateway: dict[str, Any],
    tracker: dict[str, Any],
    timeout: float,
) -> tuple[int, float]:
    capture.connect("gateway")
    since = capture.send("gateway", "?")
    if not capture.wait(
        lambda: (
            f"[GATEWAY] FOTA_READY {gateway['build_id']}" in capture.fresh_lines("gateway", since)
        ),
        BOOT_TIMEOUT,
    ):
        msg = "Gateway is unprovisioned, already armed, or has an unresolved session"
        raise TimeoutError(msg)
    started = time.monotonic()
    since = capture.send("gateway", CMD_START)

    def finished() -> bool:
        lines = capture.fresh_lines("gateway", since)
        return terminal_session(lines) is not None or any(FAIL_MARKER in line for line in lines)

    completed = capture.wait(finished, timeout)
    session = terminal_session(capture.fresh_lines("gateway", since)) if completed else None
    if session is None:
        msg = "Gateway did not authenticate a matching terminal success"
        raise TimeoutError(msg)
    _wait_ready(capture, since, tracker, session)
    return session, time.monotonic() - started


def _verify_receipt(path: Path, manifest_hash: str, fuses: bytes) -> None:
    receipt = json.loads(path.read_text())
    serial = load_hardware_registry()[DeviceRole.TRACKER].serial_number.hex()
    if (
        receipt.get("status") != SUCCEEDED
        or receipt.get("manifest_sha256") != manifest_hash
        or receipt.get("tracker_serial") != serial
        or receipt.get("expected_fuses") != fuses.hex()
    ):
        msg = "Tracker provisioning receipt does not match enrolled serial, fuses and artifacts"
        raise ValueError(msg)


def _tracker_preflight(capture: Capture, apps: dict[str, Any]) -> None:
    capture.connect("receiver", reset=True)
    try:
        _wait_ready(capture, 0, apps["1"], 1)
    except OSError as exc:
        msg = "Tracker V1 did not boot with a validated shared SD layout and runtime readiness"
        raise PermissionError(msg) from exc
    since = capture.send("receiver", "G")
    golden_crc = apps["0"]["files"]["bin"]["crc32"].upper()
    if not capture.wait(
        lambda: f"[RECEIVER] FOTA_GOLDEN_OK {golden_crc}" in capture.fresh_lines("receiver", since),
        BOOT_TIMEOUT,
    ):
        msg = "Tracker could not authenticate the provisioned Golden image on its shared card"
        raise PermissionError(msg)


def _run(
    proof: rf_proof.ProofRun,
    args: argparse.Namespace,
    manifest: dict[str, Any],
    manifest_hash: str,
    config: dict[str, Any],
) -> None:
    _approve(args.approval, _hil_plan(manifest, manifest_hash))
    if args.provision_receipt is None:
        msg = "validated Tracker provisioning receipt is required"
        raise ValueError(msg)
    apps = manifest["applications"]
    gateways = manifest["senders"]
    if any(str(target) not in apps or str(target) not in gateways for target in campaign(manifest)):
        msg = "campaign builds must cover every Receiver and Sender version"
        raise ValueError(msg)
    enrolled = load_hardware_registry()[DeviceRole.TRACKER]
    fuses = _target_fuses(enrolled.fuses, config)
    _verify_receipt(args.provision_receipt, manifest_hash, fuses)
    try:
        _check_tracker(proof, manifest, fuses, 1)
    except (OSError, ValueError) as exc:
        raise PermissionError(f"initial Tracker readback blocked: {exc}") from exc
    timing = config["fota"]["timing"]
    chunk = config["protocol"]["chunk_size"]
    timeout = (
        timing["result_ms"]
        + timing["start_timeout_ms"]
        + config["fota"]["storage"]["max_firmware_bytes"]
        // chunk
        * (timing["slot_ms"] + timing["ack_window_ms"])
        * 3
    ) / 1000
    capture = Capture(proof)
    try:
        _tracker_preflight(capture, apps)
        for target in campaign(manifest):
            row = {"from": target - 1, "to": target, "status": "FAIL"}
            try:
                gateway, tracker = gateways[str(target)], apps[str(target)]
                _gateway_program(proof, gateway, target)
                first_record = len(capture.records)
                session, elapsed = _transfer(capture, gateway, tracker, timeout)
                capture.close("gateway")
                capture.close("receiver")
                page = config["flash"]["page_bytes"]
                fragments = (tracker["image_bytes"] + page - 1) // page * (page // chunk)
                row.update(
                    session=session,
                    elapsed_seconds=elapsed,
                    readback=_check_tracker(proof, manifest, fuses, target),
                    metrics=radio_observations(
                        capture.records[first_record:],
                        f"[RECEIVER] FOTA_READY {tracker['build_id']}",
                        fragments,
                    ),
                )
                since = len(capture.lines)
                capture.connect("receiver", reset=True)
                _wait_ready(capture, since, tracker, session)
                row.update(status="PASS", persistence="PASS")
            finally:
                proof.note(f"campaign-v{target}.json", json.dumps(row, indent=2) + "\n")
    finally:
        for role in ("gateway", "receiver"):
            capture.close(role)
    if args.led_capture is not None:
        _save_led_timing(proof.run_dir, args.led_capture, apps)


def _save_led_timing(folder: Path, source: Path, apps: dict[str, Any]) -> None:
    measurements = {
        str(version): led_observations(
            source,
            version,
            apps[str(version)]["led_interval_ms"],
        )
        for version in range(1, len(apps))
    }
    (folder / "led-timing.json").write_text(json.dumps(measurements, indent=2) + "\n")
    if any(item["idle"]["status"] == FAIL for item in measurements.values()):
        msg = "independent sensor observed idle LED timing outside tolerance"
        raise ValueError(msg)


def _execute(proof: rf_proof.ProofRun, args: argparse.Namespace) -> tuple[str, str]:
    manifest, manifest_hash = verified_artifacts()
    plan = _hil_plan(manifest, manifest_hash)
    (proof.run_dir / "hil-plan.json").write_text(json.dumps(plan, indent=2) + "\n")
    missing = [role for role, port in hardware_ports().items() if not Path(port).exists()]
    if args.mode == DRY_RUN:
        print(f"HIL plan {proof.run_dir / 'hil-plan.json'}")
        print(f"Approval digest {digest(plan)}")
        return (
            ("BLOCKED", f"missing enrolled adapters: {', '.join(missing)}")
            if missing
            else ("NOT_RUN", "dry run did not open hardware")
        )
    if missing or not args.bench_ready:
        return "BLOCKED", "requires both enrolled idle adapters and the verified 915 MHz bench"
    with (ARTIFACTS / ".hil.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if rf_proof.check_port_owners(proof, "fota-preflight"):
            return "BLOCKED", "an enrolled adapter is already owned"
        _offline_verified(manifest_hash)
        config = fota_config.load(CONFIG)
        if args.mode == RUN:
            _run(proof, args, manifest, manifest_hash, config)
        else:
            _provision(proof, args, manifest, manifest_hash, config)
    return "PASS", args.mode


def main() -> int:
    """Record dry-run or live evidence, including partial runs."""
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
    parser.add_argument("--provision-receipt", type=Path)
    parser.add_argument("--led-capture", type=Path)
    args = parser.parse_args()
    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S.%fZ")
    proof = rf_proof.ProofRun(ARTIFACTS / "hil" / timestamp)
    try:
        status, reason = _execute(proof, args)
    except KeyboardInterrupt:
        status, reason = "BLOCKED", "interrupted operator run; check any active session"
    except (FileNotFoundError, PermissionError, BlockingIOError) as exc:
        status, reason = "BLOCKED", str(exc)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        status, reason = "FAIL", str(exc)
    result = {
        "status": status,
        "reason": reason,
        "campaigns_started": len(list(proof.run_dir.glob("campaign-v*.json"))),
        "led_timing": "MEASURED"
        if (proof.run_dir / "led-timing.json").exists()
        else "NOT_MEASURED",
        "power_loss": "NOT_RUN",
    }
    (proof.run_dir / "result.json").write_text(json.dumps(result, indent=2) + "\n")
    print(f"{status} {reason} ({proof.run_dir / 'result.json'})")
    if args.mode == DRY_RUN:
        return int(status == FAIL)
    return 0 if status == SUCCEEDED else (2 if status == BLOCKED else 1)


if __name__ == "__main__":
    raise SystemExit(main())
